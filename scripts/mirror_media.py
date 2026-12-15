"""Copy tweet images to this repo so the digest email never loads them from X.

Runs after build_site.py. Shahil's X blocker also blocks pbs.twimg.com, so
every tweet image, video thumbnail and avatar in docs/index.html is copied to
the repo's `media` branch and the page is rewritten to point at
raw.githubusercontent.com instead.

The `media` branch holds exactly the images the current page uses: it is
rebuilt as a single commit each run (force-pushed), so it never grows past
about a week of images. Unchanged images are not re-uploaded.

If anything here fails, the page keeps the original X image links.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import requests

from common import DOCS_DIR

BRANCH = "media"
REPO = os.environ.get("GITHUB_REPOSITORY", "sgoodka-dev/x-digest")
BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/"
TWIMG = re.compile(r"https://pbs\.twimg\.com/[^\"\s\\<>']+")
MAX_NEW = 800            # downloads per run


def git(*args, env=None, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True,
                          text=True, env=env).stdout.strip()


def name_for(url):
    path = url.split("?", 1)[0]
    ext = os.path.splitext(path)[1].lower()
    m = re.search(r"[?&]format=(\w+)", url)
    if m:
        ext = "." + m.group(1).lower()
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        ext = ".jpg"
    return hashlib.sha1(url.encode()).hexdigest()[:20] + ext


def source(url):
    """A smaller copy where X offers one (680px wide is plenty for email)."""
    if "profile_images" in url or "name=" in url:
        return [url]
    joiner = "&" if "?" in url else "?"
    return [url + joiner + "name=small", url]


def download(job):
    url, dest = job
    for u in source(url):
        try:
            r = requests.get(u, timeout=20)
            if r.ok and r.content and r.headers.get("content-type", "").startswith("image"):
                with open(dest, "wb") as f:
                    f.write(r.content)
                return True
        except requests.RequestException:
            pass
    return False


def main():
    page_path = os.path.join(DOCS_DIR, "index.html")
    page = open(page_path, encoding="utf-8").read()
    urls = sorted(set(TWIMG.findall(page)))
    if not urls:
        print("No tweet images on the page.")
        return
    want = {u: name_for(u) for u in urls}

    work = tempfile.mkdtemp(prefix="media_")
    have = False
    if git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{BRANCH}", check=False):
        have = True
        tar = subprocess.run(["git", "archive", f"origin/{BRANCH}"], check=True,
                             capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", work], input=tar, check=True)

    keep = set(want.values())
    for f in os.listdir(work):
        if f not in keep:
            os.remove(os.path.join(work, f))
    jobs = [(u, os.path.join(work, n)) for u, n in want.items()
            if not os.path.exists(os.path.join(work, n))][:MAX_NEW]
    with ThreadPoolExecutor(8) as pool:
        ok = sum(pool.map(download, jobs))
    present = set(os.listdir(work))

    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tempfile.mkdtemp(), "index"))
    git("--work-tree", work, "add", "-A", ".", env=env)
    tree = git("write-tree", env=env)
    if not have or git("rev-parse", f"origin/{BRANCH}^{{tree}}") != tree:
        commit = git("commit-tree", tree, "-m", "Tweet images for the digest")
        git("push", "-f", "origin", f"{commit}:refs/heads/{BRANCH}")
    shutil.rmtree(work, ignore_errors=True)

    mirrored = {u: BASE + n for u, n in want.items() if n in present}
    page = TWIMG.sub(lambda m: mirrored.get(m.group(0), m.group(0)), page)
    open(page_path, "w", encoding="utf-8").write(page)
    print(f"Images: {len(mirrored)}/{len(urls)} served from the repo "
          f"({ok}/{len(jobs)} downloaded this run).")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print(f"Image mirroring failed, keeping X links: {e}", file=sys.stderr)
