"""Provider: SocialData (socialdata.tools) — read-only third-party X API.

Replaced twitterapi.io, which shut down on 19 Dec 2026. Exposes the same
functions and returns tweets in the same normalised shape, so nothing else
in the pipeline changes.

Auth: Bearer token from env SOCIALDATA_KEY. Responses use the classic
Twitter v1.1 tweet format (id_str, full_text, entities, user.screen_name…).
Docs: https://docs.socialdata.tools  ·  about $0.0002 per tweet or request.
"""
import json
import os
import re
import time

import requests

BASE = "https://api.socialdata.tools"
KEY = os.environ.get("SOCIALDATA_KEY", "")
IDS_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "data", "user_ids.json")


def _req(method, path, params=None, body=None, retries=3):
    last_err = None
    for attempt in range(retries):
        try:
            r = requests.request(method, BASE + path, params=params, json=body,
                                 headers={"Authorization": f"Bearer {KEY}",
                                          "Accept": "application/json"},
                                 timeout=40)
            if r.status_code in (429, 500, 502, 503, 504):
                last_err = f"HTTP {r.status_code}"
                time.sleep(4 * (attempt + 1))
                continue
            if r.status_code == 404:
                return None
            if r.status_code >= 400:
                raise RuntimeError(f"socialdata {r.status_code} for {path}: {r.text[:150]}")
            return r.json()
        except requests.RequestException as e:
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"socialdata request failed after {retries} tries: {last_err}")


def _get(path, params=None):
    return _req("GET", path, params=params)


# ---------- normalising --------------------------------------------------

def _text(t):
    import html as _h
    return _h.unescape(t.get("full_text") or t.get("text") or "") if isinstance(t, dict) else ""


def _media(t):
    out, seen = [], set()
    for container in (t.get("extended_entities"), t.get("entities")):
        if isinstance(container, dict):
            for m in container.get("media", []) or []:
                u = m.get("media_url_https") or m.get("media_url") or ""
                if u and u not in seen:
                    seen.add(u)
                    out.append({"type": m.get("type", "photo"), "url": u})
    return out


def _links(t):
    """t.co link -> real destination. Media links map to "" (image shown)."""
    out = {}
    if not isinstance(t, dict):
        return out
    for container in (t.get("entities"), t.get("extended_entities")):
        if not isinstance(container, dict):
            continue
        for u in container.get("urls", []) or []:
            if u.get("url") and u.get("expanded_url"):
                out[u["url"]] = u["expanded_url"]
        for m in container.get("media", []) or []:
            if m.get("url"):
                out[m["url"]] = ""
    return out


def _article(t):
    a = t.get("article") if isinstance(t, dict) else None
    if not isinstance(a, dict) or not (a.get("title") or a.get("preview_text")):
        return None
    return {"title": a.get("title") or "", "preview_text": a.get("preview_text") or "",
            "cover": a.get("cover_url") or a.get("cover_media_img_url") or ""}


def _user(t):
    return (t.get("user") or {}) if isinstance(t, dict) else {}


def _norm_tweet(t, fallback_handle=""):
    user = _user(t)
    handle = user.get("screen_name") or fallback_handle
    tid = str(t.get("id_str") or t.get("id") or "")
    rt = t.get("retweeted_status")
    quoted = t.get("quoted_status")
    is_retweet = isinstance(rt, dict) or _text(t).startswith("RT @")
    if isinstance(rt, dict):
        ru = _user(rt)
        rt_author, rt_author_name = ru.get("screen_name") or "", ru.get("name") or ""
        rt_avatar = ru.get("profile_image_url_https") or ""
        rt_id = str(rt.get("id_str") or rt.get("id") or "")
        rt_reply_to_id = str(rt.get("in_reply_to_status_id_str") or "")
        rt_reply_to = rt.get("in_reply_to_screen_name") or ""
        display_text, media = _text(rt), _media(rt) or _media(t)
        links, article = _links(rt), _article(rt)
        if not quoted and isinstance(rt.get("quoted_status"), dict):
            quoted = rt["quoted_status"]
    else:
        rt_author = rt_author_name = rt_avatar = rt_id = ""
        rt_reply_to_id = rt_reply_to = ""
        display_text, media, links, article = _text(t), _media(t), _links(t), _article(t)
    qid = str(t.get("quoted_status_id_str") or "")
    quoted_out = None
    if isinstance(quoted, dict):
        qu = _user(quoted)
        quoted_out = {"article": _article(quoted),
                      "id": str(quoted.get("id_str") or quoted.get("id") or qid),
                      "author_name": qu.get("name") or "", "author": qu.get("screen_name") or "",
                      "links": _links(quoted), "media": _media(quoted), "text": _text(quoted)}
    elif qid:
        quoted_out = {"id": qid, "text": ""}     # enrich.py fills it in
    reply_id = str(t.get("in_reply_to_status_id_str") or t.get("in_reply_to_status_id") or "")
    return {
        "id": tid,
        "url": f"https://x.com/{handle}/status/{tid}" if tid else "",
        "text": display_text,
        "created_at": t.get("tweet_created_at") or t.get("created_at") or "",
        "author_handle": handle,
        "author_name": user.get("name") or "",
        "is_reply": bool(reply_id),
        "reply_to": t.get("in_reply_to_screen_name") or "",
        "reply_to_id": reply_id,
        "avatar": user.get("profile_image_url_https") or "",
        "is_retweet": is_retweet,
        "rt_author": rt_author,
        "rt_author_name": rt_author_name,
        "rt_avatar": rt_avatar,
        "rt_id": rt_id,
        "rt_reply_to_id": rt_reply_to_id,
        "rt_reply_to": rt_reply_to,
        "likes": t.get("favorite_count") or 0,
        "retweets": t.get("retweet_count") or 0,
        "media": media,
        "links": links,
        "article": article,
        "quoted": quoted_out,
    }


def _tweets(payload):
    if isinstance(payload, list):
        return [t for t in payload if isinstance(t, dict)]
    if isinstance(payload, dict):
        v = payload.get("tweets") or payload.get("data")
        if isinstance(v, list):
            return [t for t in v if isinstance(t, dict)]
    return []


# ---------- user ids (looked up once, then cached in data/user_ids.json) ----

def _load_ids():
    try:
        return json.load(open(IDS_PATH, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def user_id(handle):
    ids = _load_ids()
    key = handle.lower()
    if key in ids:
        return ids[key]
    prof = _get(f"/twitter/user/{handle}")
    if not prof or not prof.get("id_str"):
        raise RuntimeError(f"socialdata: user @{handle} not found")
    ids[key] = prof["id_str"]
    os.makedirs(os.path.dirname(IDS_PATH), exist_ok=True)
    with open(IDS_PATH, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(ids.items())), f, indent=1)
    return ids[key]


# ---------- the functions the pipeline calls ------------------------------

def fetch_user_tweets(handle, max_pages=3, newer_than_id=None, include_replies=False):
    uid = user_id(handle)
    path = f"/twitter/user/{uid}/" + ("tweets-and-replies" if include_replies else "tweets")
    out, cursor = [], None
    for _ in range(max_pages):
        payload = _get(path, {"cursor": cursor} if cursor else None)
        raw = _tweets(payload)
        if not raw:
            break
        page = [_norm_tweet(t, handle) for t in raw]
        # tweets-and-replies also returns other people's tweets in a
        # conversation; keep only this account's own.
        page = [t for t in page if (t["author_handle"] or "").lower() == handle.lower()]
        out.extend(page)
        ids = [int(t["id"]) for t in page if t["id"].isdigit()]
        if newer_than_id and ids and max(ids) <= int(newer_than_id):
            break
        cursor = payload.get("next_cursor") if isinstance(payload, dict) else None
        if not cursor:
            break
    return out


def fetch_tweets_by_ids(ids, retry_single=40):
    """Fetch tweets by id (100 per request). Any the batch call leaves out are
    tried once more one by one; deleted/private ones are skipped."""
    out = {}
    ids = [str(i) for i in ids if i]
    for k in range(0, len(ids), 100):
        payload = _req("POST", "/twitter/tweets-by-ids", body={"ids": ids[k:k + 100]})
        for t in _tweets(payload):
            n = _norm_tweet(t)
            if n["id"]:
                out[n["id"]] = n
    for i in [i for i in ids if i not in out][:retry_single]:
        try:
            t = _get(f"/twitter/tweets/{i}")
        except RuntimeError:
            continue
        if isinstance(t, dict) and (t.get("id_str") or t.get("id")):
            out[i] = _norm_tweet(t)
    return out


def fetch_thread(tweet_id, max_pages=3):
    """Tweets in the thread around tweet_id, normalised. The caller picks
    out the author's own chain."""
    out, cursor = [], None
    for _ in range(max_pages):
        payload = _get(f"/twitter/thread/{tweet_id}", {"cursor": cursor} if cursor else None)
        out += [_norm_tweet(t) for t in _tweets(payload)]
        cursor = payload.get("next_cursor") if isinstance(payload, dict) else None
        if not cursor:
            break
    return out


IMG = re.compile(r"^!\[[^\]]*\]\(([^)\s]+)[^)]*\)$")


def _md_blocks(md):
    """Article Markdown -> the simple blocks the digest renders."""
    blocks = []
    for para in re.split(r"\n\s*\n", md or ""):
        for line in para.split("\n") if re.match(r"^\s*([-*]|\d+\.)\s", para) else [para]:
            s = line.strip()
            if not s:
                continue
            m = IMG.match(s)
            if m:
                blocks.append({"type": "image", "url": m.group(1)})
            elif re.match(r"^(-{3,}|\*{3,})$", s):
                blocks.append({"type": "divider"})
            elif s.startswith("#"):
                blocks.append({"type": "header-two", "text": s.lstrip("#").strip()})
            elif s.startswith(">"):
                blocks.append({"type": "blockquote",
                               "text": re.sub(r"^>\s?", "", s, flags=re.M)})
            elif re.match(r"^[-*]\s", s):
                blocks.append({"type": "unordered-list-item", "text": s[2:].strip()})
            elif re.match(r"^\d+\.\s", s):
                blocks.append({"type": "ordered-list-item",
                               "text": re.sub(r"^\d+\.\s", "", s)})
            else:
                blocks.append({"type": "unstyled", "text": s})
    for b in blocks:   # plain text in the email: drop Markdown emphasis and links
        if "text" in b:
            t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r"\1 (\2)", b["text"])
            b["text"] = re.sub(r"(\*\*|__|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w))", "", t)
    return blocks


def fetch_article(tweet_id):
    """Full text of the X Article shared by tweet_id, or None if it isn't one."""
    payload = _get(f"/v2/twitter/article/{tweet_id}")
    if not isinstance(payload, dict):
        return None
    a = payload.get("article")
    if not isinstance(a, dict) or payload.get("markdown_source") != "article":
        return None
    return {"title": a.get("title") or "", "cover": a.get("cover_url") or "",
            "preview_text": a.get("preview_text") or "",
            "blocks": _md_blocks(payload.get("markdown") or "")}


def fetch_followings(handle, max_pages=10):
    uid = user_id(handle)
    out, cursor = [], None
    for _ in range(max_pages):
        payload = _get(f"/twitter/friends/list", {"user_id": uid, **({"cursor": cursor} if cursor else {})})
        users = (payload or {}).get("users") or []
        if not users:
            break
        for u in users:
            out.append({"handle": u.get("screen_name") or "", "name": u.get("name") or "",
                        "bio": (u.get("description") or "").replace("\n", " "),
                        "followers": u.get("followers_count") or 0,
                        "following": u.get("friends_count") or 0,
                        "tweets": u.get("statuses_count") or 0,
                        "created_at": u.get("created_at") or "",
                        "verified": bool(u.get("verified"))})
        cursor = payload.get("next_cursor")
        if not cursor:
            break
    return out
