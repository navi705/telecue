import struct

import pytest

from synth import CLUSTER, CUES, EBML, INFO, SEGMENT, TRACKS, box, ebml_id, ebml_size, el, make_mp4, make_webm
from telecue_host import mediaparse
from telecue_host.mediaparse import HEAD, ParseError


def recording(synth):
    """A read callback that records every range asked for."""
    calls = []

    def read(a, b):
        calls.append((a, b))
        return synth.read(a, b)

    return read, calls


# ---- MP4 ---------------------------------------------------------------------------------------

def test_mp4_ranges():
    m = make_mp4()
    init_end, index = mediaparse.mp4_ranges(m.read)
    assert init_end == m.init_end
    assert index == m.index
    assert m.data[index[0] + 4:index[0] + 8] == b"sidx"
    assert m.data[init_end + 1:init_end + 1 + 8][4:] == b"sidx"


def test_mp4_ranges_reads_only_the_head():
    m = make_mp4(mdat_size=200_000)
    read, calls = recording(m)
    assert mediaparse.mp4_ranges(read) == (m.init_end, m.index)
    assert calls == [(0, HEAD - 1)]


def test_mp4_64bit_box_size():
    m = make_mp4(large_free=True)
    assert mediaparse.mp4_ranges(m.read) == (m.init_end, m.index)


def test_mp4_sidx_before_moov():
    data = box(b"ftyp", bytes(16)) + box(b"sidx", bytes(44)) + box(b"moov", bytes(100))
    with pytest.raises(ParseError):
        mediaparse.mp4_ranges(lambda a, b: data[a:b + 1])


def test_mp4_without_sidx():
    data = box(b"ftyp", bytes(16)) + box(b"moov", bytes(100)) + box(b"mdat", bytes(1000))
    with pytest.raises(ParseError):
        mediaparse.mp4_ranges(lambda a, b: data[a:b + 1])


def test_mp4_sidx_past_the_head():
    data = box(b"ftyp", bytes(16)) + box(b"moov", bytes(100)) + box(b"free", bytes(HEAD)) + box(b"sidx", bytes(44))
    with pytest.raises(ParseError):
        mediaparse.mp4_ranges(lambda a, b: data[a:b + 1])


def test_mp4_zero_size_box_stops():
    data = box(b"ftyp", bytes(16)) + struct.pack(">I4s", 0, b"moov") + bytes(100)
    with pytest.raises(ParseError):
        mediaparse.mp4_ranges(lambda a, b: data[a:b + 1])


@pytest.mark.parametrize("data", [b"", b"hello world" * 100, bytes(range(256)) * 10, b"\xff" * 5000])
def test_mp4_garbage(data):
    with pytest.raises(ParseError):
        mediaparse.mp4_ranges(lambda a, b: data[a:b + 1])


# ---- WebM --------------------------------------------------------------------------------------

def test_webm_cues_first():
    w = make_webm()
    read, calls = recording(w)
    init_end, index = mediaparse.webm_ranges(read)
    assert (init_end, index) == (w.init_end, w.index)
    assert w.data[index[0]:index[0] + 4] == ebml_id(CUES)
    assert w.data[init_end + 1:init_end + 5] == ebml_id(CUES)
    assert calls == [(0, HEAD - 1)]


def test_webm_cues_after_clusters_uses_seekhead():
    w = make_webm(cues_last=True, cluster_size=100_000)
    assert w.index[0] > HEAD  # the Cues are not in the first read
    read, calls = recording(w)
    init_end, index = mediaparse.webm_ranges(read)
    assert (init_end, index) == (w.init_end, w.index)
    assert calls[0] == (0, HEAD - 1)
    assert calls[1][0] == w.index[0]  # second read: the Cues header, found via the SeekHead
    assert len(calls) == 2


def test_webm_cues_after_clusters_inside_head():
    w = make_webm(cues_last=True, cluster_size=500, clusters=3)
    assert w.index[1] < HEAD
    assert mediaparse.webm_ranges(w.read) == (w.init_end, w.index)


def test_webm_without_cues():
    header = el(EBML, el(0x4282, b"webm"))
    body = el(INFO, bytes(10)) + el(TRACKS, bytes(40)) + el(CLUSTER, bytes(4000), size_len=8)
    data = header + ebml_id(SEGMENT) + ebml_size(len(body), 8) + body
    with pytest.raises(ParseError):
        mediaparse.webm_ranges(lambda a, b: data[a:b + 1])


def test_webm_no_segment():
    header = el(EBML, el(0x4282, b"webm"))
    data = header + el(TRACKS, bytes(40)) + bytes(100)
    with pytest.raises(ParseError):
        mediaparse.webm_ranges(lambda a, b: data[a:b + 1])


@pytest.mark.parametrize("data", [b"", b"hello world" * 100, b"\x00" * 1000, b"\x1a\x45\xdf\xa3"])
def test_webm_garbage(data):
    with pytest.raises(ParseError):
        mediaparse.webm_ranges(lambda a, b: data[a:b + 1])


def test_webm_is_not_mp4():
    w = make_webm()
    with pytest.raises(ParseError):
        mediaparse.mp4_ranges(w.read)


# ---- dispatch ----------------------------------------------------------------------------------

def test_ranges_dispatch():
    m, w = make_mp4(), make_webm()
    assert mediaparse.ranges(m.read, "mp4") == (m.init_end, m.index)
    assert mediaparse.ranges(w.read, "webm") == (w.init_end, w.index)
    with pytest.raises(ParseError):
        mediaparse.ranges(w.read, "mp4")
