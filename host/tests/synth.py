"""Tiny synthetic media files with known init and index byte ranges.

make_mp4: ftyp, moov, sidx, moof, mdat (the layout of a YouTube on-demand DASH MP4).
make_webm: EBML header, Segment with SeekHead, Void, Info, Tracks, Cues, Cluster. With
cues_last=True the Cues come after the clusters (only the SeekHead says where they are).
"""
import random
import struct
from dataclasses import dataclass


@dataclass
class Synth:
    data: bytes
    init_end: int            # last byte of the init segment
    index: tuple             # (first, last) byte of sidx / Cues

    def read(self, a, b):
        """The read(a, b) callback mediaparse expects: bytes [a, b], inclusive."""
        return self.data[a:b + 1]


# ---- MP4 ---------------------------------------------------------------------------------------

def box(typ, payload=b""):
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def large_box(typ, payload=b""):
    """A box with size == 1 and a 64-bit largesize."""
    return struct.pack(">I4sQ", 1, typ, 16 + len(payload)) + payload


def make_mp4(mdat_size=4096, seed=1, large_free=False):
    ftyp = box(b"ftyp", b"dash" + b"\0\0\0\0" + b"iso6mp41")
    free = large_box(b"free", bytes(10)) if large_free else b""
    moov = box(b"moov", box(b"mvhd", bytes(100)) + box(b"trak", bytes(200)))
    head = ftyp + free + moov
    sidx = box(b"sidx", bytes(44))
    rest = box(b"moof", bytes(64)) + box(b"mdat", random.Random(seed).randbytes(mdat_size))
    return Synth(head + sidx + rest, len(head) - 1, (len(head), len(head) + len(sidx) - 1))


# ---- WebM --------------------------------------------------------------------------------------

EBML = 0x1A45DFA3
SEGMENT = 0x18538067
SEEKHEAD = 0x114D9B74
SEEK = 0x4DBB
SEEK_ID = 0x53AB
SEEK_POS = 0x53AC
VOID = 0xEC
INFO = 0x1549A966
TRACKS = 0x1654AE6B
CUES = 0x1C53BB6B
CLUSTER = 0x1F43B675


def ebml_id(eid):
    return eid.to_bytes((eid.bit_length() + 7) // 8, "big")


def ebml_size(n, length=None):
    if length is None:
        length = 1
        while n >= (1 << (7 * length)) - 1:  # all ones means "unknown size"
            length += 1
    return ((1 << (7 * length)) | n).to_bytes(length, "big")


def el(eid, payload=b"", size_len=None):
    return ebml_id(eid) + ebml_size(len(payload), size_len) + payload


def _seekhead(positions):
    """positions: {element id: position relative to the Segment data}. Fixed-width, so the
    SeekHead has the same length whatever the positions are."""
    seeks = b"".join(el(SEEK, el(SEEK_ID, ebml_id(eid)) + el(SEEK_POS, pos.to_bytes(4, "big")))
                     for eid, pos in positions.items())
    return el(SEEKHEAD, seeks)


def make_webm(cues_last=False, cluster_size=4096, clusters=1, seed=2):
    rnd = random.Random(seed)
    header = el(EBML, el(0x4286, b"\x01") + el(0x4282, b"webm"))
    void = el(VOID, bytes(20))
    info = el(INFO, el(0x2AD7B1, (1_000_000).to_bytes(3, "big")) + el(0x4489, struct.pack(">f", 1000.0)))
    tracks = el(TRACKS, el(0xAE, el(0xD7, b"\x01") + el(0x86, b"V_VP9") + bytes(30)))
    cues = el(CUES, b"".join(el(0xBB, el(0xB3, bytes([i])) + el(0xB7, bytes(8))) for i in range(3)))
    cluster_list = [el(CLUSTER, rnd.randbytes(cluster_size), size_len=8) for _ in range(clusters)]

    def layout(seekhead):
        parts = [seekhead, void, info, tracks]
        parts += cluster_list + [cues] if cues_last else [cues] + cluster_list
        return parts

    # The SeekHead lists Info, Tracks and Cues (Cues last, so the parser must look at every entry).
    targets = (INFO, TRACKS, CUES)
    parts = layout(_seekhead({t: 0 for t in targets}))
    offsets, pos = {}, 0
    for p in parts:
        offsets[id(p)] = pos
        pos += len(p)
    positions = {INFO: offsets[id(info)], TRACKS: offsets[id(tracks)], CUES: offsets[id(cues)]}
    parts = layout(_seekhead(positions))
    body = b"".join(parts)
    seg_head = ebml_id(SEGMENT) + ebml_size(len(body), 8)
    data = header + seg_head + body
    seg_data = len(header) + len(seg_head)
    tracks_start = seg_data + positions[TRACKS]
    cues_start = seg_data + positions[CUES]
    return Synth(data, tracks_start + len(tracks) - 1, (cues_start, cues_start + len(cues) - 1))
