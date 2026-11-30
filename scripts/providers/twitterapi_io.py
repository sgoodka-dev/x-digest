"""Provider: twitterapi.io — read-only third-party X API.

This is the ONLY file that talks to the tweet-data service. If twitterapi.io
ever degrades or raises prices, write a sibling module exposing the same two
functions and switch config/settings.json "provider" to its name.

Auth: X-API-Key header, key from env TWITTERAPI_KEY.
Docs: https://docs.twitterapi.io
"""
import os
import time
import requests

BASE = "https://api.twitterapi.io"
KEY = os.environ.get("TWITTERAPI_KEY", "")


def _get(path, params, retries=3):
    last_err = None
    for attempt in range(retries):
        try:
            r = requests.get(
                BASE + path,
                params=params,
                headers={"X-API-Key": KEY},
                timeout=30,
            )
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            # Don't waste retries on a definitive client answer (e.g. 402/401/404)
            if 400 <= r.status_code < 500 and r.status_code not in (408, 429):
                r.raise_for_status()
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            code = getattr(e.response, "status_code", None)
            if code and 400 <= code < 500 and code not in (408, 429):
                raise RuntimeError(f"twitterapi.io {code} for {path}: {str(e)[:150]}")
            last_err = e
            time.sleep(2 * (attempt + 1))
        except Exception as e:  # noqa: BLE001 — fail-soft, caller logs
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"twitterapi.io request failed after {retries} tries: {last_err}")


def _text(t):
    return t.get("text") or t.get("fullText") or t.get("full_text") or ""


def _media(t):
    out = []
    for container in (t.get("extendedEntities"), t.get("extended_entities"),
                      t.get("entities")):
        if isinstance(container, dict):
            for m in container.get("media", []) or []:
                out.append({"type": m.get("type", "photo"),
                            "url": m.get("media_url_https") or m.get("url") or ""})
    return out


def _links(t):
    """t.co link -> real destination. Media links map to "" (image shown)."""
    out = {}
    if not isinstance(t, dict):
        return out
    for container in (t.get("entities"), t.get("extendedEntities"),
                      t.get("extended_entities")):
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
    """The short preview X attaches to a tweet that shares an X Article."""
    a = t.get("article") if isinstance(t, dict) else None
    if not isinstance(a, dict) or not (a.get("title") or a.get("preview_text")):
        return None
    return {"title": a.get("title") or "", "preview_text": a.get("preview_text") or "",
            "cover": a.get("cover_media_img_url") or ""}


def _norm_tweet(t, fallback_handle=""):
    """Normalise one tweet defensively. For reposts, store the FULL original
    text and the original author so the digest can show it in full."""
    author = t.get("author") or {}
    handle = author.get("userName") or author.get("username") or fallback_handle
    tid = str(t.get("id") or t.get("id_str") or "")
    url = t.get("url") or t.get("twitterUrl") or (
        f"https://x.com/{handle}/status/{tid}" if tid else "")

    rt = t.get("retweeted_tweet") or t.get("retweetedTweet")
    quoted = t.get("quoted_tweet") or t.get("quotedTweet") or t.get("quoted")

    is_retweet = bool(rt) or _text(t).startswith("RT @")
    if isinstance(rt, dict):
        # Full text + original author from the nested tweet
        rt_author_obj = rt.get("author") or {}
        rt_author = rt_author_obj.get("userName") or rt_author_obj.get("username") or ""
        rt_author_name = rt_author_obj.get("name") or ""
        rt_avatar = rt_author_obj.get("profilePicture") or ""
        rt_id = str(rt.get("id") or rt.get("id_str") or "")
        display_text = _text(rt)
        media = _media(rt) or _media(t)
        links = _links(rt)
        article = _article(rt)
    else:
        rt_author = rt_author_name = rt_avatar = rt_id = ""
        display_text = _text(t)
        media = _media(t)
        links = _links(t)
        article = _article(t)

    return {
        "id": tid,
        "url": url,
        "text": display_text,
        "created_at": t.get("createdAt") or t.get("created_at") or "",
        "author_handle": handle,
        "author_name": author.get("name") or "",
        "is_reply": bool(t.get("isReply") or t.get("in_reply_to_status_id")
                         or t.get("inReplyToId")),
        "reply_to": t.get("inReplyToUsername") or "",
        # Source tweet a reply answers (digest shows max one reply per source)
        "reply_to_id": str(t.get("inReplyToId") or t.get("in_reply_to_status_id")
                           or ""),
        "avatar": author.get("profilePicture") or "",
        "is_retweet": is_retweet,
        "rt_author": rt_author,
        "rt_author_name": rt_author_name,
        "rt_avatar": rt_avatar,
        "rt_id": rt_id,
        "likes": t.get("likeCount") or t.get("favorite_count") or 0,
        "retweets": t.get("retweetCount") or t.get("retweet_count") or 0,
        "media": media,
        "links": links,
        "article": article,
        "quoted": {
            "article": _article(quoted),
            "id": str(quoted.get("id") or ""),
            "author_name": (quoted.get("author") or {}).get("name") or "",
            "links": _links(quoted),
            "author": ((quoted.get("author") or {}).get("userName")
                       or (quoted.get("author") or {}).get("username") or ""),
            "text": _text(quoted),
        } if isinstance(quoted, dict) else None,
    }


def _extract_tweets(payload):
    if isinstance(payload, list):
        return payload
    for key in ("tweets", "data"):
        v = payload.get(key)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            inner = v.get("tweets")
            if isinstance(inner, list):
                return inner
    return []


def fetch_user_tweets(handle, max_pages=3, newer_than_id=None,
                      include_replies=False):
    out, cursor = [], None
    for _ in range(max_pages):
        params = {"userName": handle}
        if include_replies:
            params["includeReplies"] = "true"
        if cursor:
            params["cursor"] = cursor
        payload = _get("/twitter/user/last_tweets", params)
        raw = _extract_tweets(payload)
        if not raw:
            break
        page = [_norm_tweet(t, handle) for t in raw]
        out.extend(page)
        if newer_than_id and all(
            t["id"] and int(t["id"]) <= int(newer_than_id) for t in page if t["id"]
        ):
            break
        cursor = payload.get("next_cursor") or payload.get("cursor")
        if not cursor or not (payload.get("has_next_page")
                              or payload.get("hasNextPage")):
            break
    return out


def fetch_tweets_by_ids(ids):
    """Fetch tweets by id (max 50 per request). Missing/deleted ones are skipped."""
    out = {}
    ids = [i for i in ids if i]
    for k in range(0, len(ids), 50):
        payload = _get("/twitter/tweets", {"tweet_ids": ",".join(ids[k:k + 50])})
        for t in _extract_tweets(payload):
            n = _norm_tweet(t)
            if n["id"]:
                out[n["id"]] = n
    return out


def fetch_article(tweet_id):
    """Full text of the X Article shared by tweet_id, or None if it isn't one.
    Blocks keep only what the digest shows: type, text, image url."""
    payload = _get("/twitter/article", {"tweet_id": tweet_id})
    a = payload.get("article") if isinstance(payload, dict) else None
    if not isinstance(a, dict) or payload.get("status") not in (None, "success"):
        return None
    blocks = []
    for b in a.get("contents") or []:
        if not isinstance(b, dict):
            continue
        item = {"type": b.get("type") or "unstyled"}
        if b.get("text"):
            item["text"] = b["text"]
        if b.get("url") and item["type"] == "image":
            item["url"] = b["url"]
        if len(item) > 1 or item["type"] == "divider":
            blocks.append(item)
    return {"title": a.get("title") or "", "cover": a.get("cover_media_img_url") or "",
            "preview_text": a.get("preview_text") or "", "blocks": blocks}


def fetch_thread(tweet_id, max_pages=3):
    """Every tweet in the conversation around tweet_id (parents, the tweet,
    replies), normalized. The caller picks out the author's own chain."""
    out, cursor = [], ""
    for _ in range(max_pages):
        params = {"tweetId": tweet_id}
        if cursor:
            params["cursor"] = cursor
        payload = _get("/twitter/tweet/thread_context", params)
        items = (payload.get("replies") or payload.get("tweets") or []
                 if isinstance(payload, dict) else [])
        out += [_norm_tweet(t) for t in items if isinstance(t, dict)]
        if not payload.get("has_next_page") or not payload.get("next_cursor"):
            break
        cursor = payload["next_cursor"]
    return out


def fetch_followings(handle, max_pages=10):
    out, cursor = [], None
    for _ in range(max_pages):
        params = {"userName": handle, "pageSize": 200}
        if cursor:
            params["cursor"] = cursor
        payload = _get("/twitter/user/followings", params)
        users = payload.get("followings") or payload.get("users") or _extract_tweets(payload)
        if not users:
            break
        for u in users:
            out.append({
                "handle": u.get("userName") or u.get("username") or "",
                "name": u.get("name") or "",
                "bio": (u.get("description") or "").replace("\n", " "),
                "followers": u.get("followers") or u.get("followersCount") or 0,
                "following": u.get("following") or u.get("followingCount") or 0,
                "tweets": u.get("statusesCount") or u.get("tweetsCount") or 0,
                "created_at": u.get("createdAt") or u.get("created_at") or "",
                "verified": bool(u.get("isBlueVerified") or u.get("verified")),
            })
        cursor = payload.get("next_cursor") or payload.get("cursor")
        if not cursor:
            break
    return out
