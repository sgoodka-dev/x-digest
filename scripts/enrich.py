"""Make recent tweets readable without visiting X.

For every tweet from the last few days (runs after fetch.py):
  * every t.co short link gets its real destination (from the API's entities,
    or failing that by asking t.co where it redirects), so the digest can link
    straight to the article instead of through twitter's redirector;
  * any link to another tweet (that isn't already the quoted tweet) is fetched
    and stored under "linked", so the digest can show it inline;
  * a reply gets the tweet it answers, stored under "parent";
  * a quoted tweet the API returned without its text is fetched and filled in;
  * a post or repost that starts a thread (🧵 / "1/" / the author replied to
    it themselves) gets the author's follow-on tweets, stored under "thread".

Fail-soft: anything that goes wrong is logged and skipped; the next run retries.
"""
import importlib
import re
import sys
from datetime import timedelta

import requests

from common import (load_accounts, archive_handles, load_settings, load_archive, save_archive,
                    parse_created, now_utc)

TCO = re.compile(r"https?://t\.co/\w+")
STATUS = re.compile(r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/\w+/status(?:es)?/(\d+)")
THREAD_HINT = re.compile(r"🧵|👇|\ba thread\b|^thread\b|(?:^|\s)\(?1\s?/\s?\d*\)?(?=\s|$)",
                         re.I | re.M)
DAYS = 6
MAX_RESOLVE = 600      # t.co lookups per run
MAX_FETCH = 300        # linked + parent tweets fetched per run
MAX_THREADS = 20       # threads walked per run
MAX_THREAD_CALLS = 12  # API calls per thread (one per post, roughly)
MAX_THREAD_LEN = 25
MAX_ARTICLES = 40      # X Articles fetched per run (100 credits each)
ARTICLE = re.compile(r"https?://(?:www\.)?(?:x|twitter)\.com/i/article/\d+")
VERSION = 3

_cache = {}


def resolve(u):
    """Where a t.co link points, without following it any further."""
    if u in _cache:
        return _cache[u]
    dest = None
    try:
        r = requests.get(u, allow_redirects=False, timeout=10,
                         headers={"User-Agent": "Mozilla/5.0 (digest link check)"})
        dest = r.headers.get("Location")
        if not dest and r.ok:
            m = (re.search(r'URL=([^"\'>]+)', r.text, re.I)
                 or re.search(r'location\.replace\("([^"]+)"\)', r.text))
            dest = m.group(1).replace("\\/", "/") if m else None
    except Exception as e:  # noqa: BLE001
        print(f"  resolve failed {u}: {e}", file=sys.stderr)
    _cache[u] = dest
    return dest


def fill_links(text, links, budget):
    for u in TCO.findall(text or ""):
        if u in links or budget[0] <= 0:
            continue
        budget[0] -= 1
        dest = resolve(u)
        if dest:
            # a link to the tweet's own photo/video: image is shown already
            links[u] = "" if re.search(r"/(photo|video)/\d+$", dest) else dest


def slim(t):
    """The parts of a fetched tweet the digest shows inline."""
    return {k: t.get(k) for k in ("id", "author_handle", "author_name", "text",
                                  "links", "media", "url", "created_at")}


def _next_post(pool, cur, author, seen):
    """The author's own reply to tweet `cur`, if we've seen one."""
    cands = [t for t in pool.values()
             if (t.get("author_handle") or "").lower() == author
             and t.get("reply_to_id") == cur and t["id"] not in seen]
    cands.sort(key=lambda t: parse_created(t.get("created_at")) or now_utc())
    return cands[0] if cands else None


def author_chain(provider, root_id, author):
    """Walk down the author's own replies from root_id: the thread.
    The API returns a tweet's direct replies, so we step one post at a time."""
    author = (author or "").lower()
    pool, chain, cur, seen, calls = {}, [], root_id, {root_id}, 0
    while len(chain) < MAX_THREAD_LEN:
        nxt = _next_post(pool, cur, author, seen)
        if not nxt:
            if calls >= MAX_THREAD_CALLS:
                break
            calls += 1
            for t in provider.fetch_thread(cur, max_pages=2):
                if t.get("id"):
                    pool.setdefault(t["id"], t)
            nxt = _next_post(pool, cur, author, seen)
            if not nxt:
                break
        chain.append(slim(nxt))
        cur = nxt["id"]
        seen.add(cur)
    print(f"  thread {root_id} @{author}: {len(chain)} more posts "
          f"({calls} calls, {len(pool)} tweets seen)")
    return chain


def main():
    settings = load_settings()
    provider = importlib.import_module(f"providers.{settings['provider']}")
    cutoff = now_utc() - timedelta(days=DAYS)
    budget = [MAX_RESOLVE]
    archives, todo, recent = {}, [], []
    self_replied = set()          # (author, tweet id) the author replied to

    for handle in archive_handles():
        arch = load_archive(handle)
        archives[handle] = arch
        for t in arch["tweets"].values():
            if (t.get("is_reply") and t.get("reply_to_id")
                    and (t.get("reply_to") or "").lower() == handle.lower()):
                self_replied.add((handle.lower(), t["reply_to_id"]))
            dt = parse_created(t.get("created_at"))
            if dt and dt >= cutoff:
                recent.append(t)
                if t.get("enriched") != VERSION:
                    todo.append(t)

    failed = set()                # tweet ids whose work didn't finish
    wanted = {}                   # tweet id to fetch -> [(tweet, kind)]
    for t in todo:
        links = t.setdefault("links", {})
        fill_links(t.get("text"), links, budget)
        q = t.get("quoted")
        if q:
            fill_links(q.get("text"), q.setdefault("links", {}), budget)
        if TCO.search(t.get("text") or "") and any(
                u not in links for u in TCO.findall(t.get("text") or "")):
            failed.add(t["id"])
        own = {t.get("id"), t.get("rt_id"), (q or {}).get("id")}
        for dest in links.values():
            m = STATUS.match(dest or "")
            if m and m.group(1) not in own:
                wanted.setdefault(m.group(1), []).append((t, "linked"))

    # Reposts collected before rt_reply_to_id existed: look the original up
    # once to learn whether it was itself a reply.
    olds = [t for t in recent if t.get("is_retweet") and t.get("rt_id")
            and "rt_reply_to_id" not in t][:150]
    if olds:
        try:
            got = provider.fetch_tweets_by_ids([t["rt_id"] for t in olds], retry_single=0)
        except Exception as e:  # noqa: BLE001
            print(f"  repost lookup failed: {e}", file=sys.stderr)
            got = None
        if got is not None:
            for t in olds:
                o = got.get(t["rt_id"]) or {}
                t["rt_reply_to_id"] = o.get("reply_to_id") or ""
                t["rt_reply_to"] = o.get("reply_to") or ""

    # Reply parents: the tweet a reply answers, or for a repost of a reply,
    # the tweet the original answers. Independent of VERSION, and retried on
    # later runs (up to 3 tries) when the parent didn't come back.
    for t in recent:
        pid = (t.get("rt_reply_to_id") if t.get("is_retweet") else t.get("reply_to_id"))
        if (pid and not (t.get("parent") or {}).get("text")
                and t.get("parent_tries", 0) < 3):
            t["parent_tries"] = t.get("parent_tries", 0) + 1
            wanted.setdefault(pid, []).append((t, "parent"))
    # Quoted tweets the API sent back as a bare id (no author or text).
    # Independent of VERSION, so it also repairs tweets enriched earlier.
    for t in recent:
        q = t.get("quoted")
        if (isinstance(q, dict) and q.get("id") and not q.get("text")
                and not q.get("unavailable")):
            wanted.setdefault(q["id"], []).append((t, "quoted"))

    # linked tweets and reply parents, fetched in batches
    ids = list(wanted)[:MAX_FETCH]
    fetched = {}
    if ids:
        try:
            fetched = provider.fetch_tweets_by_ids(ids)
        except Exception as e:  # noqa: BLE001
            print(f"  tweet fetch failed: {e}", file=sys.stderr)
            for i in ids:
                failed.update(t["id"] for t, _ in wanted[i])
    for i, uses in wanted.items():
        if i not in ids:
            failed.update(t["id"] for t, _ in uses)
            continue
        ft = fetched.get(i)
        if not ft:                            # deleted / private: nothing to show
            for t, kind in uses:
                if kind == "quoted":
                    t["quoted"]["unavailable"] = True
            continue
        item = slim(ft)
        for t, kind in uses:
            if kind == "quoted":
                q = t["quoted"]
                q.update({"author": ft.get("author_handle") or "",
                          "author_name": ft.get("author_name") or "",
                          "text": ft.get("text") or "",
                          "links": dict(ft.get("links") or {}),
                          "media": ft.get("media") or [],
                          "article": q.get("article") or ft.get("article")})
                fill_links(q["text"], q["links"], budget)
            elif kind == "parent":
                t["parent"] = item
            elif not any(x.get("id") == i for x in t.setdefault("linked", [])):
                t["linked"].append(item)

    # threads
    threads, chains = 0, {}
    for t in todo:
        if t.get("is_reply") and not t.get("is_retweet"):
            continue
        root = t.get("rt_id") if t.get("is_retweet") else t.get("id")
        author = t.get("rt_author") if t.get("is_retweet") else t.get("author_handle")
        if not root:
            continue
        if not (THREAD_HINT.search(t.get("text") or "")
                or ((author or "").lower(), root) in self_replied):
            continue
        if root in chains:                 # same thread reposted by someone else
            t["thread"] = chains[root]
            continue
        if threads >= MAX_THREADS:
            failed.add(t["id"])
            continue
        threads += 1
        try:
            chain = chains[root] = author_chain(provider, root, author)
            for c in chain:
                fill_links(c.get("text"), c.setdefault("links", {}) or {}, budget)
            t["thread"] = chain
        except Exception as e:  # noqa: BLE001
            print(f"  thread fetch failed for {root}: {e}", file=sys.stderr)
            failed.add(t["id"])

    # X Articles: fetch the full text for any tweet (or its repost, quote,
    # parent or linked tweet) that shares one. Independent of VERSION, so it
    # also backfills tweets enriched before articles were supported.
    articles, art_cache = 0, {}
    for t in recent:
        targets = [(t, t.get("rt_id") if t.get("is_retweet") else t.get("id"))]
        for key in ("quoted", "parent"):
            if isinstance(t.get(key), dict):
                targets.append((t[key], t[key].get("id")))
        targets += [(x, x.get("id")) for x in t.get("linked") or []]
        for obj, tid in targets:
            if not tid or obj.get("article_full") or obj.get("article_none"):
                continue
            hay = [obj.get("text") or ""] + list((obj.get("links") or {}).values())
            if not (obj.get("article") or any(ARTICLE.search(h or "") for h in hay)):
                continue
            if tid not in art_cache:
                if articles >= MAX_ARTICLES:
                    continue
                articles += 1
                try:
                    art_cache[tid] = provider.fetch_article(tid) or False
                except Exception as e:  # noqa: BLE001
                    print(f"  article fetch failed for {tid}: {e}", file=sys.stderr)
                    continue
            if art_cache[tid]:
                obj["article_full"] = art_cache[tid]
            else:
                obj["article_none"] = True

    done = 0
    for t in todo:
        if t["id"] not in failed:
            t["enriched"] = VERSION
            done += 1
    for handle, arch in archives.items():
        save_archive(handle, arch)
    print(f"Enriched {done}/{len(todo)} tweets; {MAX_RESOLVE - budget[0]} t.co lookups; "
          f"{len(fetched)}/{len(ids)} linked/parent tweets; {threads} threads; "
          f"{articles} articles.")


if __name__ == "__main__":
    main()
