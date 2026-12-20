"""Checks GitHub Releases for a newer version and installs it."""
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

from version import __version__

REPO = "vktungureanu-collab/poe2-build-overlay"
ASSET_NAME = "PoE2BuildOverlay-Setup.exe"
API = "https://api.github.com/repos/%s/releases/latest" % REPO
RELEASES_PAGE = "https://github.com/%s/releases" % REPO


def parse_version(v):
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


def _get(url, timeout=10):
    req = urllib.request.Request(url, headers={
        "User-Agent": "PoE2BuildOverlay/%s" % __version__,
        "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout)


def check():
    """Returns {"version", "url", "notes"} if a newer release exists, else None."""
    with _get(API) as r:
        data = json.loads(r.read().decode("utf-8"))
    tag = data.get("tag_name", "")
    if parse_version(tag) <= parse_version(__version__):
        return None
    asset = next((a for a in data.get("assets", []) if a.get("name") == ASSET_NAME), None)
    if not asset:
        return None
    return {"version": tag.lstrip("v"), "url": asset["browser_download_url"],
            "notes": (data.get("body") or "").strip()[:400]}


def download(url, progress=lambda pct: None):
    path = os.path.join(tempfile.gettempdir(), ASSET_NAME)
    with _get(url, timeout=60) as r, open(path, "wb") as fh:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if total:
                progress(int(done * 100 / total))
    return path


def run_installer(path):
    """Starts the installer silently; it closes this app, updates, and relaunches it."""
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     creationflags=flags, close_fds=True)
