"""Find the init segment and the index of a single-file DASH representation.

YouTube's adaptive files are on-demand DASH files: MP4 has ftyp, moov (end of init), sidx (index),
then moof/mdat pairs. WebM has the EBML header, then Segment with SeekHead/Info/Tracks (end of init)
and Cues (index), usually right after the headers. A DASH manifest needs both byte ranges.
"""
import struct

HEAD = 65536


class ParseError(Exception):
    pass


def mp4_ranges(read):
    """read(a, b) -> bytes. Returns (init_end, (index_start, index_end))."""
    b = read(0, HEAD - 1)
    i, init_end = 0, None
    while i + 8 <= len(b):
        size, typ = struct.unpack(">I4s", b[i:i + 8])
        if size == 1:
            if i + 16 > len(b):
                break
            size = struct.unpack(">Q", b[i + 8:i + 16])[0]
        if typ == b"moov":
            init_end = i + size - 1
        elif typ == b"sidx":
            if init_end is None:
                raise ParseError("sidx before moov")
            return init_end, (i, i + size - 1)
        if size < 8:
            break
        i += size
    raise ParseError("no sidx box in the first 64 KiB")


def _vint(b, i, keep_marker=False):
    if i >= len(b):
        raise ParseError("truncated EBML")
    first, length, mask = b[i], 1, 0x80
    while length <= 8 and not first & mask:
        mask >>= 1
        length += 1
    if length > 8 or i + length > len(b):
        raise ParseError("bad EBML length")
    val = first if keep_marker else first & (mask - 1)
    for k in range(1, length):
        val = (val << 8) | b[i + k]
    return val, length


EBML_SEGMENT = 0x18538067
EBML_SEEKHEAD = 0x114D9B74
EBML_TRACKS = 0x1654AE6B
EBML_CUES = 0x1C53BB6B
EBML_CLUSTER = 0x1F43B675


def webm_ranges(read):
    b = read(0, HEAD - 1)
    i = 0
    _, n = _vint(b, i, True)
    i += n
    size, n = _vint(b, i)
    i += n + size                       # skip the EBML header
    eid, n = _vint(b, i, True)
    if eid != EBML_SEGMENT:
        raise ParseError("no Segment element")
    i += n
    _, n = _vint(b, i)
    i += n
    seg_data, init_end, cues_pos = i, None, None
    while i < len(b) - 12:
        start = i
        eid, n = _vint(b, i, True)
        i += n
        size, n = _vint(b, i)
        i += n
        if eid == EBML_TRACKS:
            init_end = i + size - 1
        elif eid == EBML_CUES:
            return (init_end if init_end is not None else start - 1), (start, i + size - 1)
        elif eid == EBML_SEEKHEAD:
            pos = _cues_from_seekhead(b[i:i + size])
            if pos is not None:
                cues_pos = seg_data + pos
        elif eid == EBML_CLUSTER:
            break
        i += size
    if cues_pos is None or init_end is None:
        raise ParseError("Cues not found")
    h = read(cues_pos, cues_pos + 15)
    _, n1 = _vint(h, 0, True)
    size, n2 = _vint(h, n1)
    return init_end, (cues_pos, cues_pos + n1 + n2 + size - 1)


def _cues_from_seekhead(body):
    j = 0
    while j < len(body):
        _, n1 = _vint(body, j, True)
        size, n2 = _vint(body, j + n1)
        seek = body[j + n1 + n2:j + n1 + n2 + size]
        k, target, pos = 0, None, None
        while k < len(seek):
            cid, m1 = _vint(seek, k, True)
            csize, m2 = _vint(seek, k + m1)
            val = seek[k + m1 + m2:k + m1 + m2 + csize]
            if cid == 0x53AB:
                target = int.from_bytes(val, "big")
            elif cid == 0x53AC:
                pos = int.from_bytes(val, "big")
            k += m1 + m2 + csize
        if target == EBML_CUES:
            return pos
        j += n1 + n2 + size
    return None


def ranges(read, container):
    return webm_ranges(read) if container == "webm" else mp4_ranges(read)
