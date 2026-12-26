"""One-off: download the photos and videos of the tweets in data/oneoff.json
into data/oneoff_media/ (so they can be attached to an email)."""
import json
import os

import requests

from common import ROOT

d = json.load(open(os.path.join(ROOT, "data", "oneoff.json"), encoding="utf-8"))
out = os.path.join(ROOT, "data", "oneoff_media")
os.makedirs(out, exist_ok=True)
for tid, v in d.items():
    raw = v["raw"]
    media = ((raw.get("extended_entities") or raw.get("extendedEntities") or raw.get("entities") or {}).get("media")) or []
    for i, m in enumerate(media):
        url, ext = m.get("media_url_https"), "jpg"
        mp4 = [x for x in (m.get("video_info") or {}).get("variants") or []
               if x.get("content_type") == "video/mp4"]
        if mp4:
            url, ext = max(mp4, key=lambda x: x.get("bitrate") or 0)["url"], "mp4"
        if not url:
            continue
        if ext == "jpg":
            url += "?name=medium"
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        path = os.path.join(out, f"{tid}_{i}.{ext}")
        open(path, "wb").write(r.content)
        print(path, len(r.content))
