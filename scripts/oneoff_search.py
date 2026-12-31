"""One-off: run the searches in config/oneoff_search.txt (one query per line)
through SocialData and save the top results to data/oneoff_search.json, so a
tweet seen elsewhere (e.g. linked from a newsletter) can be found by its words."""
import json
import os

from common import CONFIG_DIR, ROOT
from providers import socialdata as api


def main():
    out = {}
    for line in open(os.path.join(CONFIG_DIR, "oneoff_search.txt"), encoding="utf-8"):
        q = line.split("#", 1)[0].strip()
        if not q:
            continue
        res = []
        for kind in ("Top", "Latest"):
            try:
                p = api._get("/twitter/search", {"query": q, "type": kind})
            except RuntimeError as e:
                print(f"{q!r} {kind}: {e}")
                continue
            for t in api._tweets(p)[:20]:
                n = api._norm_tweet(t)
                n["views"] = t.get("views_count")
                if all(r["id"] != n["id"] for r in res):
                    res.append(n)
        out[q] = res
        print(f"{q!r}: {len(res)} results")
    with open(os.path.join(ROOT, "data", "oneoff_search.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
