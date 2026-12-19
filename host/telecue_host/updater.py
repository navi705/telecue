"""Keeps yt-dlp current. Sites change often and an old yt-dlp stops working within weeks.

A new release is installed with pip into a staging folder while the host runs, and it takes effect at
the next start: activate() moves it into place and puts it first on sys.path, before anything imports
yt_dlp. The running process never mixes old and new modules, and a failed download changes nothing.
"""
import importlib.metadata
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

from .paths import data_dir, data_file

log = logging.getLogger(__name__)

PYPI = "https://pypi.org/pypi/yt-dlp/json"
CHECK_EVERY = 24 * 3600
OVERLAY, NEXT, STAGING = "ytdlp-overlay", "ytdlp-next", "ytdlp-next.tmp"
MARKER = "telecue-version.txt"


# What PyPI may tell us, checked before it reaches pip: a version like 2026.12.12 (or .1 more), and a
# plain version pin for yt-dlp-ejs. Anything else (a URL, extras, markers) is ignored.
_VERSION = re.compile(r"\d{4}\.\d{1,2}\.\d{1,2}(\.\d+)?")
_PIN = re.compile(r"(==|>=|<=|~=|!=|<|>)\d+(\.\d+)*(,(==|>=|<=|~=|!=|<|>)\d+(\.\d+)*)*")


def _vkey(version):
    return tuple(int(x) for x in re.findall(r"\d+", version or ""))


def _read_marker(folder):
    try:
        with open(os.path.join(folder, MARKER), encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def _installed_version():
    try:
        return importlib.metadata.version("yt-dlp")
    except importlib.metadata.PackageNotFoundError:
        return None


def activate():
    """Call before anything imports yt_dlp. Returns the yt-dlp version that will be used."""
    base = data_dir()
    nxt, overlay = os.path.join(base, NEXT), os.path.join(base, OVERLAY)
    if _read_marker(nxt):
        old = overlay + ".old"
        shutil.rmtree(old, ignore_errors=True)
        try:
            if os.path.isdir(overlay):
                os.replace(overlay, old)
            os.replace(nxt, overlay)
            log.info("activated yt-dlp %s", _read_marker(overlay))
        except OSError as e:
            log.warning("could not activate the downloaded yt-dlp: %s", e)
        shutil.rmtree(old, ignore_errors=True)
    bundled, downloaded = _installed_version(), _read_marker(overlay)
    if downloaded and _vkey(downloaded) > _vkey(bundled):
        sys.path.insert(0, overlay)
        return downloaded
    if downloaded:  # the installer put a newer one into the venv since
        shutil.rmtree(overlay, ignore_errors=True)
    return bundled


def discard_overlay():
    """The downloaded yt-dlp does not import: fall back to the installed one from the next start."""
    overlay = os.path.join(data_dir(), OVERLAY)
    if overlay in sys.path:
        shutil.rmtree(overlay + ".bad", ignore_errors=True)
        try:
            os.replace(overlay, overlay + ".bad")
        except OSError:
            pass


def _state():
    try:
        with open(data_file("updater.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(state):
    try:
        with open(data_file("updater.json"), "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        pass


def _latest():
    req = urllib.request.Request(PYPI, headers={"User-Agent": "Telecue", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        info = json.load(r)["info"]
    version = info.get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ValueError(f"unexpected yt-dlp version on PyPI: {version!r}")
    ejs = None
    for spec in info.get("requires_dist") or []:
        m = re.match(r"\s*yt-dlp-ejs\s*([^;]+)", spec if isinstance(spec, str) else "")
        if m:
            pin = m.group(1).replace(" ", "")
            if _PIN.fullmatch(pin):
                ejs = "yt-dlp-ejs" + pin
            else:
                log.warning("ignoring an unexpected yt-dlp-ejs requirement: %r", pin[:100])
    return version, ejs


def _pip_install(target, requirements):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    # stdout must not be inherited: it is the pipe to Chrome.
    # -I and --isolated: no user site, no pip.ini or PIP_* settings, nothing from the current folder.
    # --only-binary: wheels only, so installing never runs a package's build code.
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--isolated",
                        "--disable-pip-version-check", "--no-input", "--quiet", "--no-deps",
                        "--only-binary=:all:", "--target", target, *requirements],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=600, creationflags=flags)
    if r.returncode != 0:
        raise RuntimeError(r.stdout.decode("utf-8", "replace")[-500:])


def check_now(current):
    """Download a newer yt-dlp if there is one. Returns its version, or None."""
    state = _state()
    state["checked"] = time.time()
    _save_state(state)
    latest, ejs = _latest()
    pending = _read_marker(os.path.join(data_dir(), NEXT))
    if _vkey(latest) <= _vkey(pending or current):
        return None
    base = data_dir()
    staging, nxt = os.path.join(base, STAGING), os.path.join(base, NEXT)
    shutil.rmtree(staging, ignore_errors=True)
    log.info("downloading yt-dlp %s", latest)
    _pip_install(staging, [f"yt-dlp=={latest}"] + ([ejs] if ejs else []))
    with open(os.path.join(staging, MARKER), "w", encoding="utf-8") as f:
        f.write(latest)
    shutil.rmtree(nxt, ignore_errors=True)
    os.replace(staging, nxt)
    log.info("yt-dlp %s is ready for the next start", latest)
    return latest


def start(current, enabled, on_ready, first_delay=120):
    """Check once a day in the background while the host runs."""
    def loop():
        time.sleep(first_delay)
        while True:
            try:
                if enabled() and time.time() - _state().get("checked", 0) >= CHECK_EVERY:
                    version = check_now(current)
                    if version:
                        on_ready(version)
            except Exception as e:  # noqa: BLE001 - offline, PyPI down, pip failed: try tomorrow
                log.info("yt-dlp update check failed: %s", e)
            time.sleep(3600)

    threading.Thread(target=loop, name="updater", daemon=True).start()
