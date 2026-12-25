"""Checks GitHub Releases for a newer version and installs it."""
import json
import os
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

from version import __version__

REPO = "vktungureanu-collab/poe2-build-overlay"
ASSET_NAME = "PoE2BuildOverlay-Setup.exe"
API = "https://api.github.com/repos/%s/releases/latest" % REPO
RELEASES_PAGE = "https://github.com/%s/releases" % REPO

# Release assets are served from github.com and redirected to GitHub's asset CDN.
TRUSTED_HOSTS = ("github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class UpdateError(Exception):
    """The update could not be downloaded safely; nothing will be installed."""


def _require_trusted(url):
    u = urllib.parse.urlsplit(url or "")
    if u.scheme != "https" or (u.hostname or "").lower() not in TRUSTED_HOSTS:
        raise UpdateError("refusing to download the update from %s" % (u.hostname or url))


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
    digest = (asset.get("digest") or "").lower()
    return {"version": tag.lstrip("v"), "url": asset["browser_download_url"],
            "sha256": digest[len("sha256:"):] if digest.startswith("sha256:") else None,
            "size": asset.get("size"),
            "notes": (data.get("body") or "").strip()[:400]}


def download(url, progress=lambda pct: None, sha256=None, size=None):
    """Downloads the installer into a new private temp folder and verifies it.

    Raises UpdateError (and leaves nothing on disk) unless the file came from GitHub over
    HTTPS, is complete, and matches the release's SHA-256 digest.
    """
    _require_trusted(url)
    sha256 = (sha256 or "").lower()
    if not _SHA256.match(sha256):
        raise UpdateError("the release has no SHA-256 digest, so it can't be verified; "
                          "download it from the Releases page instead")
    folder = tempfile.mkdtemp(prefix="poe2ov_update_")
    path = os.path.join(folder, ASSET_NAME)
    try:
        with _get(url, timeout=60) as r:
            _require_trusted(r.geturl())          # after any redirects
            total = int(r.headers.get("Content-Length") or 0)
            expected = size or total
            h, done, shown = hashlib.sha256(), 0, -1
            with open(path, "wb") as fh:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    if expected:
                        pct = min(100, int(done * 100 / expected))
                        if pct != shown:
                            shown = pct
                            progress(pct)
        if (total and done != total) or (size and done != size):
            raise UpdateError("download incomplete (%d of %d bytes)" % (done, expected))
        if h.hexdigest() != sha256:
            raise UpdateError("the downloaded installer doesn't match the release's SHA-256")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return path


def run_installer(path):
    """Starts the installer silently; it closes this app, updates, and relaunches it."""
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     creationflags=flags, close_fds=True)
