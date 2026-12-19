"""SponsorBlock segments (sponsor.ajay.app). Only the first 4 hex chars of the video ID's SHA-256 are
sent, so the server does not learn which video is playing."""
import hashlib
import json
import math
import logging
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

API = "https://sponsor.ajay.app/api/skipSegments/"


def segments(video_id, categories, timeout=4):
    """Sorted [(start, end, category)] to skip, [] when none or on any error."""
    if not video_id or not categories:
        return []
    prefix = hashlib.sha256(video_id.encode()).hexdigest()[:4]
    query = urllib.parse.urlencode({"categories": json.dumps(list(categories)),
                                    "actionTypes": json.dumps(["skip"])})
    req = urllib.request.Request(f"{API}{prefix}?{query}", headers={"User-Agent": "Telecue"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code != 404:  # 404 = no segments for any video with this prefix
            log.info("sponsorblock HTTP %s", e.code)
        return []
    except (OSError, ValueError) as e:
        log.info("sponsorblock unavailable: %s", e)
        return []
    out = []
    for video in data if isinstance(data, list) else []:
        if not isinstance(video, dict) or video.get("videoID") != video_id:
            continue
        segments = video.get("segments")
        for s in segments if isinstance(segments, list) else []:
            try:
                start, end = float(s["segment"][0]), float(s["segment"][1])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if not (math.isfinite(start) and math.isfinite(end) and start >= 0):
                continue
            if end - start >= 1 and s.get("actionType", "skip") == "skip":
                out.append((start, end, s.get("category", "sponsor")))
    return sorted(out)
