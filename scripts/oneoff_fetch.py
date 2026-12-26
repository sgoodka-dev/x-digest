"""One-off: for each tweet in config/oneoff_roots.txt, fetch it and its replies
and quote tweets via SocialData, keep the TOP_N most-liked replies+quotes, and
write them (raw + normalised) to data/oneoff.json. Quoted tweets inside those
are stored too. Not used by the digest. Run via the 'One-off tweet fetch'
workflow, followed by oneoff_media.py."""
import json
import os
import re

from common import CONFIG_DIR, ROOT
from providers import socialdata as api

TOP_N = 20


def pages(path, max_pages):
    out, cursor = [], None
    for _ in range(max_pages):
        p = api._get(path, {"cursor": cursor} if cursor else None)
        out += api._tweets(p)
        cursor = p.get("next_cursor") if isinstance(p, dict) else None
        if not cursor:
            break
    return out


def main():
    roots = []
    for line in open(os.path.join(CONFIG_DIR, "oneoff_roots.txt"), encoding="utf-8"):
        m = re.search(r"/status/(\d{8,25})|^\s*(\d{8,25})", line.split("#", 1)[0])
        if m:
            roots.append(m.group(1) or m.group(2))
    out = {}

    def keep(t, role, root):
        tid = str(t.get("id_str") or t.get("id"))
        out.setdefault(tid, {"raw": t, "norm": api._norm_tweet(t), "role": role, "root": root})
        q = t.get("quoted_status")
        if isinstance(q, dict):
            keep(q, "quoted", root)

    for root in roots:
        got = api._req("POST", "/twitter/tweets-by-ids", body={"ids": [root]})
        for t in api._tweets(got):
            keep(t, "root", root)
        replies = pages(f"/twitter/tweets/{root}/comments", 25)
        quotes = pages(f"/twitter/tweets/{root}/quotes", 10)
        author = (out.get(root, {}).get("norm") or {}).get("author_handle", "").lower()
        # the author's own replies are the thread: keep them all, in order
        for t in sorted(replies, key=lambda t: int(t.get("id_str") or 0)):
            if str(t.get("id_str")) != root and (t.get("user") or {}).get("screen_name", "").lower() == author:
                keep(t, "thread", root)
        cand = {}
        for t in replies:
            if str(t.get("id_str")) == root or (t.get("user") or {}).get("screen_name", "").lower() == author:
                continue
            cand[str(t.get("id_str"))] = (t, "reply")
        for t in quotes:
            if (t.get("user") or {}).get("screen_name", "").lower() == author:
                continue
            cand.setdefault(str(t.get("id_str")), (t, "quote"))
        top = sorted(cand.values(), key=lambda x: x[0].get("favorite_count") or 0, reverse=True)[:TOP_N]
        for i, (t, role) in enumerate(top, 1):
            keep(t, role, root)
            out[str(t.get("id_str"))]["rank"] = i
        print(f"{root}: {len(replies)} replies, {len(quotes)} quotes fetched; kept top {len(top)}")
    with open(os.path.join(ROOT, "data", "oneoff.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
