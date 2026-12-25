"""Getting Mobalytics .build files into the app.

Three ways in, all ending in import_files():
  1. fetch_from_mobalytics(url): opens the build page in the Edge (or Chrome) already
     installed on the PC, in the background, and presses the page's own
     "Download Build File" button. Experimental: depends on the page layout.
  2. DownloadsWatcher: picks up .build / .zip files you download yourself.
  3. import_files(paths): files chosen by hand.

Files are grouped per guide using the "link" field inside each .build file, so all
variants (Starter, Act 1..., Endgame) of one guide land in one folder and a later
download of the same guide updates it in place.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
import zlib

from core import BUILDS_DIR, ensure_data_dir

MOBA_RE = re.compile(r"^https?://(www\.)?mobalytics\.gg/poe-2/", re.I)


# --------------------------------------------------------------------------- #
#  Reading and grouping .build files
# --------------------------------------------------------------------------- #
def read_build_bytes(raw):
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("inventory_slots"), list):
        return None
    return data


def variant_label(data):
    name = data.get("name") or ""
    return (name.split(" - ")[0].strip() or "Build")[:40]


def guide_title(data):
    """'Act 1 - [1.0] Stormlord Duelist - League' -> 'Stormlord Duelist'."""
    name = data.get("name") or ""
    rest = name.split(" - ", 1)[1] if " - " in name else name
    rest = re.sub(r"^\s*\[[^\]]*\]\s*", "", rest)          # drop "[1.0]"
    rest = rest.split(" - ")[0].strip()                     # drop "- League"
    if rest:
        return rest
    link = data.get("link") or ""
    slug = link.rstrip("/").rsplit("/", 1)[-1]
    return slug.replace("-", " ").title() or "Imported build"


def safe_name(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", s).strip(" .")
    return s[:60] or "Imported build"


def norm_link(link):
    return (link or "").split("?")[0].split("#")[0].rstrip("/").lower()


def _first_build_in(folder_path):
    for f in sorted(os.listdir(folder_path)):
        if f.lower().endswith(".build"):
            try:
                with open(os.path.join(folder_path, f), "rb") as fh:
                    return read_build_bytes(fh.read())
            except OSError:
                return None
    return None


def folder_for(data):
    """Existing folder holding the same guide, or a new name.

    Guides are matched by their link; a guide without a link is matched by its title
    against folders whose builds have no link either.
    """
    ensure_data_dir()
    link = norm_link(data.get("link"))
    title = guide_title(data)
    for d in sorted(os.listdir(BUILDS_DIR)):
        p = os.path.join(BUILDS_DIR, d)
        if not os.path.isdir(p):
            continue
        other = _first_build_in(p)
        if not other:
            continue
        other_link = norm_link(other.get("link"))
        if link and other_link == link:
            return d
        if not link and not other_link and guide_title(other) == title:
            return d
    base = safe_name(title)
    name, n = base, 2
    while os.path.exists(os.path.join(BUILDS_DIR, name)):
        name = "%s (%d)" % (base, n)
        n += 1
    return name


# Reading one damaged or unusual zip member can raise any of these; skip just that member.
_ZIP_MEMBER_ERRORS = (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError,
                      EOFError, ValueError, zlib.error)


def _iter_payloads(path):
    """Yields raw .build bytes from a .build file or a .zip of them."""
    low = path.lower()
    try:
        if low.endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    if info.filename.lower().endswith(".build") and info.file_size < 5_000_000:
                        try:
                            raw = z.read(info)
                        except _ZIP_MEMBER_ERRORS:
                            continue
                        yield raw
        elif low.endswith(".build"):
            with open(path, "rb") as fh:
                yield fh.read()
    except _ZIP_MEMBER_ERRORS:
        return


_IMPORT_LOCK = threading.Lock()


def _write_atomic(path, raw):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(raw)
    os.replace(tmp, path)


def import_files(paths):
    """Returns {folder_name: [variant labels]} for everything imported.

    Imports run one at a time (the fetch thread and the Tk thread both call this).
    """
    with _IMPORT_LOCK:
        ensure_data_dir()
        result = {}
        for path in paths:
            chosen = {}                       # guide key -> folder, for this source file
            for raw in _iter_payloads(path):
                data = read_build_bytes(raw)
                if not data:
                    continue
                key = norm_link(data.get("link")) or "title:" + guide_title(data)
                folder = chosen.get(key) or folder_for(data)
                chosen[key] = folder
                dest_dir = os.path.join(BUILDS_DIR, folder)
                os.makedirs(dest_dir, exist_ok=True)
                label = variant_label(data)
                _write_atomic(os.path.join(dest_dir, safe_name(label) + ".build"), raw)
                result.setdefault(folder, []).append(label)
        return result


def link_of_folder(folder):
    p = os.path.join(BUILDS_DIR, folder)
    for f in sorted(os.listdir(p)) if os.path.isdir(p) else []:
        if f.lower().endswith(".build"):
            with open(os.path.join(p, f), "rb") as fh:
                data = read_build_bytes(fh.read())
            if data and data.get("link"):
                return data["link"]
    return None


# --------------------------------------------------------------------------- #
#  Downloads folder watcher
# --------------------------------------------------------------------------- #
def downloads_dir():
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                            ("d", ctypes.c_ubyte * 8)]
            # FOLDERID_Downloads {374DE290-123F-4565-9164-39C4925E467B}
            fid = GUID(0x374DE290, 0x123F, 0x4565,
                       (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None,
                                                          ctypes.byref(out)) == 0:
                path = out.value
                ctypes.windll.ole32.CoTaskMemFree(out)
                if path and os.path.isdir(path):
                    return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


class DownloadsWatcher:
    """Call poll() every couple of seconds; returns finished new .build/.zip paths."""

    def __init__(self, folder=None):
        self.folder = folder or downloads_dir()
        self.started = time.time() - 2
        self.seen = {}
        self.pending = {}

    def poll(self):
        out = []
        try:
            names = os.listdir(self.folder)
        except OSError:
            return out
        now = time.time()
        for n in names:
            low = n.lower()
            if not (low.endswith(".build") or low.endswith(".zip")):
                continue
            p = os.path.join(self.folder, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_mtime < self.started or self.seen.get(p) == st.st_mtime:
                continue
            # wait until the size stops changing (browser still writing)
            prev = self.pending.get(p)
            if prev and prev[0] == st.st_size and now - prev[1] >= 1.5:
                self.pending.pop(p, None)
                self.seen[p] = st.st_mtime
                if low.endswith(".build") or any(True for _ in _iter_payloads(p)):
                    out.append(p)
            elif not prev or prev[0] != st.st_size:
                self.pending[p] = (st.st_size, now)
        return out


# --------------------------------------------------------------------------- #
#  Direct fetch through the PC's own Edge / Chrome (experimental)
# --------------------------------------------------------------------------- #
class FetchError(Exception):
    pass


def save_downloads(downloads, out_dir):
    """Saves Playwright downloads into out_dir under safe, unique file names."""
    paths = []
    for i, d in enumerate(downloads):
        raw = (d.suggested_filename or "").replace("\\", "/")
        name = safe_name(os.path.basename(raw)) if raw else ""
        if not name or name == "Imported build":
            name = "build_%d.build" % i
        path = os.path.join(out_dir, "%02d_%s" % (i, name))
        d.save_as(path)
        paths.append(path)
    return paths


def fetch_and_import(url, status=lambda msg: None):
    """Fetches the guide into a private temp folder, imports it, and always removes the folder."""
    out_dir = tempfile.mkdtemp(prefix="poe2ov_")
    try:
        return import_files(fetch_from_mobalytics(url, status=status, out_dir=out_dir))
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def fetch_from_mobalytics(url, status=lambda msg: None, timeout=60, out_dir=None):
    """Returns a list of downloaded file paths in out_dir. Raises FetchError."""
    if not MOBA_RE.match(url or ""):
        raise FetchError("That isn't a mobalytics.gg/poe-2/ link.")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise FetchError("Direct fetch isn't available in this copy of the app.")

    if out_dir is None:
        out_dir = tempfile.mkdtemp(prefix="poe2ov_")
    downloads = []
    status("Opening the guide in Edge (hidden)…")
    with sync_playwright() as p:
        browser, last_err = None, None
        for channel in ("msedge", "chrome"):
            try:
                browser = p.chromium.launch(channel=channel, headless=True)
                break
            except Exception as e:     # browser not installed
                last_err = e
        if browser is None:
            raise FetchError("Couldn't start Edge or Chrome (%s)." % str(last_err)[:80])
        try:
            probe = browser.new_page()
            ua = probe.evaluate("navigator.userAgent").replace("HeadlessChrome", "Chrome")
            probe.close()
            ctx = browser.new_context(accept_downloads=True, user_agent=ua,
                                      viewport={"width": 1400, "height": 1000}, locale="en-US")
            page = ctx.new_page()
            page.on("download", lambda d: downloads.append(d))
            page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)

            for label in ("Accept All", "Accept all", "I Accept", "Agree", "AGREE", "Accept"):
                try:
                    page.get_by_role("button", name=label, exact=True).first.click(timeout=1200)
                    break
                except Exception:
                    pass

            status("Pressing “Download Build File”…")
            btn = page.get_by_role("button", name=re.compile(r"download build file", re.I)).first
            try:
                btn.wait_for(state="visible", timeout=30000)
            except Exception:
                raise FetchError("Couldn't find the “Download Build File” button on that page.")
            btn.scroll_into_view_if_needed()
            btn.click()

            # some pages open a dialog first ("Download all" etc.)
            page.wait_for_timeout(3000)
            if not downloads:
                more = page.get_by_role("button", name=re.compile(r"download", re.I))
                for i in range(min(more.count(), 4)):
                    try:
                        b = more.nth(i)
                        if b.is_visible():
                            b.click(timeout=2000)
                            page.wait_for_timeout(1500)
                            if downloads:
                                break
                    except Exception:
                        pass

            deadline, last_n, stable = time.time() + 25, -1, time.time()
            while time.time() < deadline:
                page.wait_for_timeout(500)
                if len(downloads) != last_n:
                    last_n, stable = len(downloads), time.time()
                elif downloads and time.time() - stable > 3:
                    break
            if not downloads:
                raise FetchError("The page didn't start a download.")
            return save_downloads(downloads, out_dir)
        finally:
            try:
                browser.close()
            except Exception:
                pass
