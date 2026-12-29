"""Build the X digest email (run by the scheduled Claude task, not by GitHub).

Usage: python3 digest_email.py IDX_HTML ACCOUNTS_TXT OUT_DIR [NOW_ISO]

Reads the tweets embedded in docs/index.html, keeps everything collected since
the previous digest, applies the per-person caps and writes OUT_DIR/body.html
and OUT_DIR/subj.txt. Prints COUNT= and WARN= lines for the task to act on.

Rules (Shahil's spec):
  * Digest goes out Sun, Tue, Fri (Substack digest covers Mon, Thu, Sat),
    so each digest covers everything since the previous digest day at 18:20.
  * Per person: at most 3 posts + 1 reply + 1 repost, each sorted by likes.
  * At most one reply per source tweet.
  * A repost of another followed account is dropped — the original shows
    under its own author instead.
"""
import datetime
import hashlib
import html
import json
import re
import sys
from zoneinfo import ZoneInfo

EXCLUDE = {"matthewclifford", "thezvi"}
RUN_WEEKDAYS = {6, 1, 4}             # Python weekday(): Sun, Tue, Fri
BOUNDARY = (18, 20)                  # UK time the digest window closes
CAP_POSTS, CAP_REPLIES, CAP_REPOSTS = 3, 1, 1

LON = ZoneInfo("Europe/London")
UTC = datetime.timezone.utc


def pd(s):
    try:
        d = datetime.datetime.fromisoformat((s or "").replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except Exception:
        return None


def window(now):
    loc = now.astimezone(LON)
    end = loc.replace(hour=BOUNDARY[0], minute=BOUNDARY[1], second=0, microsecond=0)
    if end > loc:
        end -= datetime.timedelta(days=1)
    start = end - datetime.timedelta(days=1)
    for _ in range(7):                       # back to the previous digest day
        if start.weekday() in RUN_WEEKDAYS:
            break
        start -= datetime.timedelta(days=1)
    start = start.replace(hour=BOUNDARY[0], minute=BOUNDARY[1])
    # Last daily-schedule digest went out Mon 2 Nov 2026; don't repeat it.
    start = max(start, datetime.datetime(2026, 11, 2, 18, 20, tzinfo=LON))
    return start.astimezone(UTC), end.astimezone(UTC)


def esc(s):
    return html.escape(s or "", quote=True)


URL_RE = re.compile(r"https?://[^\s<]+")
ARTICLE_RE = re.compile(r"https?://(?:www\.)?(?:x|twitter)\.com/i/article/\d+")
STATUS_RE = re.compile(r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/\w+/status(?:es)?/(\d+)")


def body_text(s, links=None, shown_ids=(), hide_article=False):
    """Tweet text -> HTML. t.co links become their real destination; links to
    the tweet's own media or to tweets already shown inline are dropped."""
    links = links or {}
    s = html.unescape(s or "")     # the API sends &amp; &gt; etc. already escaped
    out, last = [], 0
    for m in URL_RE.finditer(s or ""):
        out.append(esc(s[last:m.start()]))
        last = m.end()
        u = m.group(0)
        if u in links:
            dest = links[u]
            sm = STATUS_RE.match(dest or "")
            if not dest or (sm and sm.group(1) in shown_ids):
                continue
            u = dest
        if hide_article and ARTICLE_RE.match(u):
            continue
        shown = re.sub(r"^https?://(www\.)?", "", u)
        if len(shown) > 32:
            shown = shown[:30] + "…"
        out.append(f"<a href='{esc(u)}'>{esc(shown)}</a>")
    out.append(esc((s or "")[last:]))
    txt = "".join(out).strip()
    txt = re.sub(r"(?<![\w/'>])@(\w{1,15})",
                 r"<a href='https://x.com/\1'>@\1</a>", txt)
    return txt.replace("\n", "<br>")


def clip(s, n=280):
    s = s or ""
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " …"


def num(n):
    n = int(n or 0)
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1000:
        return f"{n/1000:.1f}K".replace(".0K", "K")
    return str(n)


PALETTE = ["#1d9bf0", "#7856ff", "#f91880", "#00ba7c", "#ff7a00", "#536471"]


def avatar(url, name):
    if url:
        return f"<img class=av src='{esc(url)}' width=40 height=40 alt=''>"
    initial = esc((name or "?").strip()[:1].upper() or "?")
    colour = PALETTE[sum(map(ord, name or "?")) % len(PALETTE)]
    return f"<div class=avl style='background:{colour}'>{initial}</div>"


def article_html(a):
    """An X Article in full: title, cover, then its paragraphs, headings,
    lists, quotes and images. Falls back to the preview if that's all we have."""
    if not a:
        return ""
    out = ["<div class=art>"]
    if a.get("cover"):
        out.append(f"<img class=med src='{esc(a['cover'])}' alt=''>")
    out.append(f"<div class=artt>{esc(a.get('title'))}</div>")
    blocks = a.get("blocks")
    if not blocks:
        out.append(f"<div class=artp>{body_text(a.get('preview_text'))}</div>")
    n = 0
    for b in blocks or []:
        ty, tx = b.get("type") or "unstyled", b.get("text") or ""
        n = n + 1 if ty == "ordered-list-item" else 0
        if ty == "image" and b.get("url"):
            out.append(f"<img class=med src='{esc(b['url'])}' alt=''>")
        elif ty == "divider":
            out.append("<div class=arthr></div>")
        elif tx:
            txt = body_text(tx)
            if ty.startswith("header"):
                out.append(f"<div class=arth>{txt}</div>")
            elif ty == "unordered-list-item":
                out.append(f"<div class=artl>&#8226; {txt}</div>")
            elif ty == "ordered-list-item":
                out.append(f"<div class=artl>{n}. {txt}</div>")
            elif ty == "blockquote":
                out.append(f"<div class=artq>{txt}</div>")
            else:
                out.append(f"<div class=artp>{txt}</div>")
    out.append("<div class=mc>X Article</div></div>")
    return "".join(out)


def art_of(x):
    return x.get("article_full") or x.get("article")


ARTICLES = {}      # key -> {"art", "name", "handle", "likes"}; filled by card()
_CTX = {"likes": 0}


def art_ref(art, name, handle):
    """A one-line pointer in the tweet; the article itself goes at the bottom
    of the email if there's room ({ARTNOTE:key} is filled in by main())."""
    if not art:
        return ""
    key = hashlib.md5(f"{handle}|{art.get('title')}".encode()).hexdigest()[:12]
    prev = ARTICLES.get(key)
    if not prev or _CTX["likes"] > prev["likes"]:
        ARTICLES[key] = {"art": art, "name": name, "handle": handle,
                         "likes": _CTX["likes"]}
    return (f"<div class=artref>&#128240; X Article: <b>{esc(art.get('title'))}</b>"
            f"{{ARTNOTE:{key}}}</div>")


def embed(e, cls="q"):
    """A quoted, linked or replied-to tweet, shown in full inside the card."""
    name = e.get("author_name")
    head = (f"<b>{esc(name)}</b> <span class=g>@{esc(e.get('author'))}</span>"
            if name else f"<b>@{esc(e.get('author'))}</b>")
    img = ""
    pics = [m for m in (e.get("media") or []) if m.get("url")]
    if pics:
        img = (f"<a href='{esc(pics[0]['url'])}'><img class=med "
               f"src='{esc(pics[0]['url'])}' alt=''></a>")
    art = art_of(e)
    return (f"<div class={cls}>{head}<br>"
            f"{body_text(e.get('text'), e.get('links'), hide_article=bool(art))}"
            f"{img}{art_ref(art, e.get('author_name'), e.get('author'))}</div>")


def as_embed(x):
    return {"id": x.get("id"), "author": x.get("author_handle"),
            "author_name": x.get("author_name"), "text": x.get("text"),
            "links": x.get("links"), "media": x.get("media"),
            "article": x.get("article"), "article_full": x.get("article_full")}


def thread_html(items):
    """The author's follow-on tweets, each in full, under the first one."""
    if not items:
        return ""
    parts = [f"<div class=thh>&#129525; Thread &#183; {len(items)} more "
             f"post{'s' if len(items) != 1 else ''}</div>"]
    for i, x in enumerate(items, 2):
        pics = [m for m in (x.get("media") or []) if m.get("url")]
        img = (f"<a href='{esc(pics[0]['url'])}'><img class=med "
               f"src='{esc(pics[0]['url'])}' alt=''></a>") if pics else ""
        parts.append(f"<div class=th><span class=g>{i}/</span> "
                     f"{body_text(x.get('text'), x.get('links'))}{img}</div>")
    return "".join(parts)


def card(t):
    _CTX["likes"] = int(t.get("likes") or 0)
    rt = t.get("is_retweet")
    top = ""
    if rt:
        name = t.get("rt_author_name") or t.get("rt_author") or ""
        handle = t.get("rt_author") or ""
        av = avatar(t.get("rt_avatar"), name)
        top = f"<div class=lab>&#8635; {esc(t.get('author_name') or t.get('author_handle'))} reposted</div>"
    else:
        name = t.get("author_name") or t.get("author_handle")
        handle = t.get("author_handle")
        av = avatar(t.get("avatar"), name)
    when = pd(t["created_at"]).astimezone(LON).strftime("%a %-d %b · %H:%M")
    reply = ""
    par = t.get("parent") if (t.get("parent") or {}).get("text") else None
    if (t.get("is_reply") and not rt) or (rt and par):
        to = (t.get("rt_reply_to") if rt else t.get("reply_to")) or (par or {}).get("author_handle")
        reply = (f"<div class=rep>Replying to <span class=bl>@{esc(to)}</span></div>"
                 if to else "<div class=rep>Reply</div>")
        if par:
            reply += embed(as_embed(par), "pa")
    text = t.get("text") or ""
    if t.get("is_reply") and not rt:          # X hides the leading @handles
        text = re.sub(r"^(@\w{1,15}\s+)+", "", text) or text
    embeds = []
    if t.get("quoted") and t["quoted"].get("text"):
        embeds.append(t["quoted"])
    for lt in t.get("linked") or []:
        if (lt.get("text") and all(lt.get("id") != e.get("id") for e in embeds)
                and lt.get("id") != (par or {}).get("id")):
            embeds.append(as_embed(lt))
    shown_ids = {e.get("id") for e in embeds if e.get("id")}
    q = "".join(embed(e) for e in embeds)
    media = ""
    imgs = [m for m in (t.get("media") or []) if m.get("url")]
    if imgs:
        m = imgs[0]
        tag = "&#9654; Video" if m.get("type") in ("video", "animated_gif") else ""
        more = f"+{len(imgs)-1} more" if len(imgs) > 1 else ""
        cap = " · ".join(x for x in (tag, more) if x)
        media = (f"<a href='{esc(m['url'])}'><img class=med src='{esc(m['url'])}' alt=''></a>"
                 + (f"<div class=mc>{cap}</div>" if cap else ""))
    return (
        f"<div class=t>{top}<table cellpadding=0 cellspacing=0 width='100%'><tr>"
        f"<td class=al valign=top>{av}</td><td valign=top>"
        f"<div class=hd><b class=nm>{esc(name)}</b> <span class=g>@{esc(handle)} · {when}</span></div>"
        f"{reply}<div class=tx>{body_text(text, t.get('links'), shown_ids, bool(art_of(t)))}</div>"
        f"{media}{art_ref(art_of(t), name, handle)}{q}"
        f"{thread_html(t.get('thread'))}"
        f"<div class=ft><span class=lk>&#9829; {num(t.get('likes'))}</span>"
        f"<span class=rt>&#8635; {num(t.get('retweets'))}</span>"
        f"<a href='{esc(t.get('url'))}'>Open on X &#8599;</a></div>"
        f"</td></tr></table></div>"
    )


FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
LINK = "color:#1d9bf0;text-decoration:none"
BUDGET = 120_000   # max email size in bytes; lowest-liked items dropped beyond this
MAX_ATTACHMENTS = 90

# Mail apps (Yahoo, Gmail) strip <style> blocks, so every style is inlined.
STYLES = {
    "d": f"font-family:{FONT};max-width:600px;margin:0 auto;padding:16px 12px;color:#0f1419",
    "sec": "margin:26px 0 10px;font-size:13px;color:#536471",
    "secb": "font-size:16px;color:#0f1419",
    "t": "background:#fff;border:1px solid #e1e8ed;border-radius:16px;"
         "padding:12px 16px;margin:0 0 10px;font-size:15px;line-height:21px;color:#0f1419",
    "lab": "font-size:13px;color:#536471;font-weight:600;margin:0 0 6px 52px",
    "al": "width:52px",
    "av": "width:40px;height:40px;border-radius:50%;display:block",
    "avl": "width:40px;height:40px;border-radius:50%;color:#fff;"
           "font-weight:700;font-size:18px;line-height:40px;text-align:center",
    "hd": "line-height:20px",
    "nm": "",
    "g": "color:#536471",
    "rep": "font-size:14px;color:#536471;margin-top:2px",
    "bl": "color:#1d9bf0",
    "tx": "margin-top:4px;word-wrap:break-word",
    "med": "display:block;width:100%;max-width:520px;border-radius:14px;margin-top:10px",
    "mc": "font-size:12px;color:#536471;margin-top:4px",
    "q": "border:1px solid #cfd9de;border-radius:14px;padding:10px 12px;margin-top:10px;"
         "font-size:14px;line-height:19px",
    "ft": "margin-top:10px;font-size:13px;color:#536471",
    "pa": "background:#f7f9f9;border:1px solid #e1e8ed;border-radius:14px;"
          "padding:10px 12px;margin:6px 0 8px;font-size:14px;line-height:19px;color:#536471",
    "artref": "border:1px solid #cfd9de;border-radius:12px;padding:8px 12px;margin-top:10px;"
              "font-size:14px;color:#536471",
    "art": "border:1px solid #cfd9de;border-radius:14px;padding:12px 14px;margin-top:10px",
    "artt": "font-size:18px;font-weight:800;line-height:23px;margin:8px 0 4px",
    "arth": "font-size:16px;font-weight:700;margin-top:14px",
    "artp": "margin-top:8px;word-wrap:break-word",
    "artl": "margin-top:4px;padding-left:12px;word-wrap:break-word",
    "artq": "border-left:3px solid #cfd9de;padding-left:10px;margin-top:8px;color:#536471",
    "arthr": "border-top:1px solid #eff3f4;margin:12px 0",
    "thh": "margin-top:12px;font-size:13px;font-weight:600;color:#536471",
    "th": "border-top:1px solid #eff3f4;padding-top:8px;margin-top:8px;word-wrap:break-word",
    "lk": "color:#f91880;margin-right:16px",
    "rt": "color:#00ba7c;margin-right:16px",
    "op": LINK + ";font-size:13px",
}


def inline(body):
    def sub(m):
        css = STYLES.get(m.group(1), "")
        if not css and not m.group(2):
            return ""
        if m.group(2):
            css = css + ";" + m.group(2)
        return f"style=\"{css}\""
    body = re.sub(r"class=(\w+)(?: style='([^']*)')?", sub, body)
    # any link without its own style gets X blue (stops purple visited links)
    return re.sub(r"<a href=", f"<a style=\"{LINK}\" href=", body)


PORTAL_URL = "https://claude.ai/artifact/6bqp2AwMhLNcnuf9MN7eqY"    # the digest portal (a claude.ai page); linked at the top of the email


def portal_links(text, links):
    """Real destinations of a tweet's links, in order (media links left out)."""
    out = []
    for u in URL_RE.findall(text or ""):
        d = (links or {}).get(u, u)
        if d and d not in out:
            out.append(d)
    return out


def portal_tweet(x, handle_key="author_handle"):
    """One tweet (or quoted/parent/thread tweet) as plain data for the portal."""
    if not x:
        return None
    links = x.get("links") or {}
    art = art_of(x)
    return {
        "id": x.get("id"), "author": x.get(handle_key) or x.get("author"),
        "name": x.get("author_name"), "created": x.get("created_at"),
        "text": html.unescape(re.sub(r"https?://t\.co/\w+", "", x.get("text") or "")).strip(),
        "links": [u for u in portal_links(x.get("text"), links) if "t.co/" not in u],
        "media": [m.get("url") for m in (x.get("media") or []) if m.get("url")],
        "article": ({"title": art.get("title"), "blocks": art.get("blocks") or [],
                     "preview": art.get("preview_text") or ""} if art else None),
    }


def portal_item(t):
    rt = bool(t.get("is_retweet"))
    item = portal_tweet(t)
    if rt:
        item["author"] = t.get("rt_author") or item["author"]
        item["name"] = t.get("rt_author_name") or item["name"]
        item["reposted_by"] = t.get("author_handle")
    item.update({
        "account": t.get("author_handle"), "url": t.get("url"),
        "likes": int(t.get("likes") or 0), "retweets": int(t.get("retweets") or 0),
        "kind": "repost" if rt else ("reply" if t.get("is_reply") else "post"),
        "reply_to": t.get("rt_reply_to") if rt else t.get("reply_to"),
        "parent": portal_tweet(t.get("parent")) if (t.get("parent") or {}).get("text") else None,
        "quoted": portal_tweet(t.get("quoted"), "author") if (t.get("quoted") or {}).get("text") else None,
        "linked": [portal_tweet(x) for x in (t.get("linked") or []) if x.get("text")],
        "thread": [portal_tweet(x) for x in (t.get("thread") or [])],
    })
    return item


def main():
    idx, accounts_path, out = sys.argv[1], sys.argv[2], sys.argv[3]
    now = pd(sys.argv[4]) if len(sys.argv) > 4 else datetime.datetime.now(UTC)
    h = open(idx, encoding="utf-8").read()
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', h, re.S)
    data = json.loads(m.group(1).replace("<\\/", "</")) if m else []
    followed = set()
    try:
        for line in open(accounts_path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#"):
                followed.add(line.lstrip("@").lower())
    except OSError:
        pass
    followed |= {(t.get("author_handle") or "").lower() for t in data}

    start, end = window(now)

    def keep(t):
        if (t.get("author_handle") or "").lower() in EXCLUDE:
            return False
        c = pd(t.get("created_at"))
        if not c:
            return False
        f = pd(t.get("fetched_at"))
        if f and t.get("added_by_you"):      # hand-picked: shown whatever its age
            return start < f <= end
        if f:
            return start < f <= end and c >= now - datetime.timedelta(days=5)
        return start < c <= end

    seen, rows = set(), []
    for t in data:
        if keep(t) and t.get("id") not in seen:
            seen.add(t.get("id"))
            rows.append(t)

    by = {}
    for t in rows:
        by.setdefault(t["author_handle"], []).append(t)

    likes = lambda t: int(t.get("likes") or 0)  # noqa: E731
    in_threads = {x.get("id") for t in rows for x in (t.get("thread") or [])}
    order = sorted(by, key=lambda a: max(pd(t["created_at"]) for t in by[a]), reverse=True)
    picks = {}
    for hdl in order:
        ts = by[hdl]
        posts = [t for t in ts if not t.get("is_retweet") and not t.get("is_reply")]
        replies = [t for t in ts if t.get("is_reply") and not t.get("is_retweet")
                   and t.get("id") not in in_threads]
        reposts = [t for t in ts if t.get("is_retweet")
                   and (t.get("rt_author") or "").lower() not in followed]
        best = {}
        for r in sorted(replies, key=likes, reverse=True):
            key = r.get("reply_to_id") or ("@" + (r.get("reply_to") or r.get("id") or ""))
            best.setdefault(key, r)
        chosen = (sorted(posts, key=likes, reverse=True)[:CAP_POSTS]
                  + sorted(best.values(), key=likes, reverse=True)[:CAP_REPLIES]
                  + sorted(reposts, key=likes, reverse=True)[:CAP_REPOSTS])
        if chosen:
            picks[hdl] = chosen

    # Keep the email under BUDGET so it can be sent in one piece: drop the
    # lowest-liked reposts, then replies, then posts, until it fits.
    cards = {t["id"]: inline(card(t)) for ts in picks.values() for t in ts}
    size = sum(len(c.encode()) for c in cards.values()) + 400 * len(picks) + 2000
    rank = lambda t: (0 if t.get("is_retweet") else 1 if t.get("is_reply") else 2,  # noqa: E731
                      likes(t))
    pool = sorted((t for ts in picks.values() for t in ts), key=rank)
    while size > BUDGET and pool:
        t = pool.pop(0)
        picks[t["author_handle"]].remove(t)
        size -= len(cards[t["id"]].encode())
        if not picks[t["author_handle"]]:
            del picks[t["author_handle"]]
            size -= 400

    # X Articles go at the bottom, only in space the tweets leave over:
    # most-liked first, skipped if they don't fit.
    used = set()
    for t in (t for ts in picks.values() for t in ts):
        used |= {k for k in ARTICLES if "{ARTNOTE:" + k + "}" in cards[t["id"]]}
    art_parts, notes = [], {}
    for k in sorted(used, key=lambda k: -ARTICLES[k]["likes"]):
        a = ARTICLES[k]
        part = inline(
            f"<div class=t><div class=hd><b class=nm>{esc(a['name'])}</b> "
            f"<span class=g>@{esc(a['handle'])}</span></div>{article_html(a['art'])}</div>")
        n = len(part.encode())
        if size + n <= BUDGET:
            art_parts.append(part)
            size += n
            notes[k] = " &#183; full text at the bottom"
        else:
            notes[k] = " &#183; too long to include this time"
    for tid in cards:
        cards[tid] = re.sub(r"\{ARTNOTE:(\w+)\}", lambda m: notes.get(m.group(1), ""),
                            cards[tid])

    sections, shown_total, hidden_total = [], 0, 0
    for hdl in order:
        if hdl not in picks:
            hidden_total += len(by[hdl])
            continue
        ts, chosen = by[hdl], picks[hdl]
        hidden = len(ts) - len(chosen)
        shown_total += len(chosen)
        hidden_total += hidden
        nm = esc(ts[0].get("author_name") or hdl)
        extra = f" · {len(chosen)} of {len(ts)}" if hidden else ""
        sections.append(
            inline(f"<div class=sec><b class=secb>{nm}</b> <a href='https://x.com/{esc(hdl)}'>@{esc(hdl)}</a>{extra}</div>")
            + "".join(cards[t["id"]] for t in chosen))

    warn = ""
    um = re.search(r"updated (\d\d \w{3} \d{4}, \d\d:\d\d) UTC", h)
    upd = (datetime.datetime.strptime(um.group(1), "%d %b %Y, %H:%M").replace(tzinfo=UTC)
           if um else None)
    if not upd or (end - upd).total_seconds() > 10 * 3600:
        when = upd.astimezone(LON).strftime("%a %d %b %H:%M") if upd else "unknown"
        warn = ("<div class=t style='background:#fff4e5;color:#8a4b00;font-size:14px'>"
                f"Heads-up: tweet collection last ran {when} (UK). This digest may be "
                "incomplete &#8212; anything missed will appear in the next one.</div>")

    ds = end.astimezone(LON).strftime("%A %-d %B")
    since = start.astimezone(LON).strftime("%A")
    na = len(sections)
    tws = "tweet" if shown_total == 1 else "tweets"
    acc = "account" if na == 1 else "accounts"
    trimmed = f" · {hidden_total} lower-liked hidden" if hidden_total else ""
    body = (
        "<table role=presentation width='100%' cellpadding=0 cellspacing=0 "
        "bgcolor='#f7f9f9' style='background:#f7f9f9'><tr><td>"
        f"<div class=d>"
        f"<div style='font-size:22px;font-weight:800'>Your X digest</div>"
        f"<div style='font-size:13px;color:#536471;margin-top:2px'>{ds} &#183; "
        f"{shown_total} {tws} from {na} {acc} since {since} evening{trimmed}</div>"
        + (f"<div style='margin:10px 0 4px'><a href='{PORTAL_URL}' style='display:inline-block;"
           "background:#1d9bf0;color:#fff;text-decoration:none;font-weight:700;font-size:14px;"
           "padding:8px 14px;border-radius:999px'>Open in your digest portal &#8599;</a>"
           "<span style='font-size:12px;color:#536471;margin-left:8px'>mark hits, save to Obsidian, "
           "ask about a tweet, make flashcards</span></div>" if PORTAL_URL else "")
        + warn + "".join(sections)
        + (inline("<div class=sec><b class=secb>&#128240; X Articles</b></div>")
           + "".join(art_parts) if art_parts else "")
        + "<div style='color:#8b98a5;font-size:11px;margin-top:28px;text-align:center'>"
        "Top posts by likes from your chosen accounts. No algorithm, no scroll.</div></div>"
        "</td></tr></table>"
    )
    body = inline(body)
    body = re.sub(r"\s+", " ", body).strip()
    # Pictures go in as inline attachments (cid:), which the sending tool
    # fetches from these URLs; mail apps and tools that drop linked images
    # still show them. Same picture, same attachment.
    atts, cids = [], {}
    def to_cid(m):
        u = html.unescape(m.group(2))
        if u not in cids:
            if len(atts) >= MAX_ATTACHMENTS:
                return f"src='{m.group(2)}'"
            name = re.sub(r"[^\w.-]", "", u.split("?")[0].rsplit("/", 1)[-1]) or "image.jpg"
            if "." not in name:
                name += ".jpg"
            cids[u] = f"img{len(atts)}"
            atts.append({"filename": f"{len(atts):02d}-{name}", "url": u, "contentId": cids[u]})
        return f"src='cid:{cids[u]}'"
    body = re.sub(r"(?<=<img )([^>]*?)src='([^']+)'", lambda m: m.group(1) + to_cid(m), body)
    # A picture the sender can't fetch would fail the whole email: check each
    # one and put any that don't answer back as a plain link.
    import urllib.request
    ok = []
    for a in atts:
        try:
            req = urllib.request.Request(a["url"], method="HEAD")
            good = urllib.request.urlopen(req, timeout=15).status == 200
        except Exception:
            good = False
        if good:
            ok.append(a)
        else:
            body = body.replace(f"src='cid:{a['contentId']}'", f"src='{esc(a['url'])}'")
    atts = ok
    with open(f"{out}/attachments.json", "w", encoding="utf-8") as f:
        json.dump(atts, f, ensure_ascii=False)
    open(f"{out}/body.html", "w", encoding="utf-8").write(body)
    portal = {"date": end.astimezone(LON).strftime("%Y-%m-%d"), "title": ds,
              "since": start.astimezone(LON).isoformat(), "until": end.astimezone(LON).isoformat(),
              "count": shown_total,
              "accounts": [{"handle": h_, "name": by[h_][0].get("author_name") or h_,
                            "collected": len(by[h_]),
                            "tweets": [portal_item(t) for t in picks[h_]]}
                           for h_ in order if h_ in picks]}
    with open(f"{out}/portal.json", "w", encoding="utf-8") as f:
        json.dump(portal, f, ensure_ascii=False, separators=(",", ":"))
    open(f"{out}/subj.txt", "w", encoding="utf-8").write(
        f"X digest: {shown_total} {tws} \u2014 {ds}")
    print(f"COUNT={shown_total}")
    print("WARN=" + ("yes" if warn else "no"))
    print(f"BYTES={len(body.encode())}")
    print(f"IMAGES={len(atts)}")


if __name__ == "__main__":
    main()
