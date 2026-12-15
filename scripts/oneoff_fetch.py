"""One-off: fetch the tweets in config/oneoff_ids.txt with full raw data
(entities, media incl. video variants) into data/oneoff.json. Not used by the
digest. Run via the 'One-off tweet fetch' workflow."""
import json
import os
import re

from common import CONFIG_DIR, ROOT
from providers import twitterapi_io as api


def main():
    ids = []
    for line in open(os.path.join(CONFIG_DIR, "oneoff_ids.txt"), encoding="utf-8"):
        m = re.search(r"\d{8,25}", line.split("#", 1)[0])
        if m:
            ids.append(m.group(0))
    out = {}
    for k in range(0, len(ids), 50):
        payload = api._get("/twitter/tweets", {"tweet_ids": ",".join(ids[k:k + 50])})
        for t in api._extract_tweets(payload):
            out[str(t.get("id"))] = {"raw": t, "norm": api._norm_tweet(t)}
    with open(os.path.join(ROOT, "data", "oneoff.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"Fetched {len(out)}/{len(ids)}")


if __name__ == "__main__":
    main()
