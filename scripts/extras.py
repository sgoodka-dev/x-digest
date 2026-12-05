"""Fetch the tweets listed in config/extra_tweets.txt into the "_extra" archive,
so they appear in the next digest alongside the followed accounts' tweets.
Each is fetched once; fetched_at is the time it was added, which decides which
digest it lands in. Fail-soft."""
import importlib
import os
import re
import sys

from common import CONFIG_DIR, load_settings, load_archive, save_archive, now_utc

EXTRA = "_extra"


def wanted_ids():
    p = os.path.join(CONFIG_DIR, "extra_tweets.txt")
    if not os.path.exists(p):
        return []
    ids = []
    for line in open(p, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        m = re.search(r"(?:status(?:es)?/)?(\d{8,25})", line)
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    return ids


def main():
    arch = load_archive(EXTRA)
    todo = [i for i in wanted_ids() if i not in arch["tweets"]]
    if not todo:
        print("No new extra tweets.")
        return
    provider = importlib.import_module(f"providers.{load_settings()['provider']}")
    try:
        got = provider.fetch_tweets_by_ids(todo)
    except Exception as e:  # noqa: BLE001
        print(f"Extra tweet fetch failed: {e}", file=sys.stderr)
        return
    stamp = now_utc().isoformat()
    for tid, t in got.items():
        t["fetched_at"] = stamp
        t["added_by_you"] = True
        arch["tweets"][tid] = t
    save_archive(EXTRA, arch)
    print(f"Added {len(got)}/{len(todo)} extra tweets: {', '.join(got) or 'none'}")


if __name__ == "__main__":
    main()
