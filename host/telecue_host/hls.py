"""HLS through the proxy: every URI in a playlist is replaced by a proxy URL.

The proxy only ever fetches URLs it found in playlists of a session it created itself, so the TV
(or anyone else) cannot make it fetch arbitrary addresses.
"""
import re
import threading
import urllib.parse

_URI_ATTR = re.compile(r'URI="([^"]+)"')
_EXTINF = re.compile(r"#EXTINF:\s*(\d+(?:\.\d*)?)")
STUB = 0.1  # s: a last segment shorter than this holds no picture


class UrlTable:
    """Maps short ids to the absolute URLs a session may fetch."""

    def __init__(self):
        self._by_id = {}
        self._by_url = {}
        self._lock = threading.Lock()

    def add(self, url):
        with self._lock:
            uid = self._by_url.get(url)
            if uid is None:
                uid = self._by_url[url] = str(len(self._by_id))
                self._by_id[uid] = url
            return uid

    def get(self, uid):
        return self._by_id.get(uid)


def is_playlist(body, content_type=""):
    return "mpegurl" in (content_type or "").lower() or body.lstrip()[:7] == b"#EXTM3U"


def rewrite(text, playlist_url, table, base):
    """Rewrite a playlist so all its URIs point at base + "/h/<id>"."""
    def proxied(uri):
        absolute = urllib.parse.urljoin(playlist_url, uri.strip())
        if not absolute.startswith(("http://", "https://")):
            return uri
        return f"{base}/h/{table.add(absolute)}"

    out = []
    for line in text.splitlines():
        if line.startswith("#"):
            line = _URI_ATTR.sub(lambda m: f'URI="{proxied(m.group(1))}"', line)
        elif line.strip():
            line = proxied(line)
        out.append(line)
    return "\n".join(out) + "\n"


def filter_variants(text, max_height):
    """Drop variants taller than max_height from a master playlist (keeps at least one)."""
    lines = text.splitlines()
    if not any(l.startswith("#EXT-X-STREAM-INF") for l in lines):
        return text
    variants, others, i = [], [], 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines):
            m = re.search(r"RESOLUTION=\d+x(\d+)", line)
            variants.append((int(m.group(1)) if m else 0, line, lines[i + 1]))
            i += 2
            continue
        others.append(line)
        i += 1
    keep = [v for v in variants if v[0] <= max_height] or [min(variants, key=lambda v: v[0])]
    return "\n".join(others + [x for v in keep for x in v[1:]]) + "\n"


def drop_stub(text):
    """Drop the last segment of a finished media playlist when it is too short to hold a picture.

    YouTube ends its playlists with a segment of 15 to 60 ms that is empty or holds one audio frame.
    The TV stops for good when it loads that one, about 10 s before the end of the video."""
    lines = text.splitlines()
    if not any(l.strip() == "#EXT-X-ENDLIST" for l in lines):
        return text
    uris = [i for i, l in enumerate(lines) if l.strip() and not l.startswith("#")]
    if len(uris) < 2:
        return text
    before, last = uris[-2], uris[-1]
    found = [m for m in map(_EXTINF.match, lines[before + 1:last]) if m]
    if not found or float(found[-1].group(1)) >= STUB:
        return text
    return "\n".join(lines[:before + 1] + lines[last + 1:]) + "\n"


def first_media_playlist(text, playlist_url):
    """URL of the first variant of a master playlist, or None for a media playlist."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines):
            return urllib.parse.urljoin(playlist_url, lines[i + 1].strip())
    return None


def first_segment(text, playlist_url):
    """(segment URL, has EXT-X-MAP) of a media playlist."""
    has_map = "#EXT-X-MAP" in text
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            return urllib.parse.urljoin(playlist_url, line.strip()), has_map
    return None, has_map


def segment_hints(head, has_map):
    """Cast media hints: the receiver must be told TS vs fMP4 vs packed audio up front."""
    if has_map:
        return {"hlsSegmentFormat": "fmp4", "hlsVideoSegmentFormat": "fmp4"}
    if head[:1] == b"\x47":
        return {"hlsSegmentFormat": "ts", "hlsVideoSegmentFormat": "mpeg2_ts"}
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xF6 == 0xF0):  # ADTS
        return {"hlsSegmentFormat": "aac"}
    return {"hlsSegmentFormat": "fmp4", "hlsVideoSegmentFormat": "fmp4"}
