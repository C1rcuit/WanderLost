"""Metadata stripping for photos served through a share link (audit L3).

Stored photos are never changed: they keep every byte, GPS included, and
signed-in viewers get them as stored. Only the anonymous share path
(/s/<token>/img/<name>) sends the result of strip(), which cuts metadata
segments out of the file and copies everything else byte for byte. Pixels
are never decoded or re-encoded.

    JPEG  drops APP1 (EXIF and XMP, including extended XMP) and APP13
          (Photoshop IRB / IPTC). Everything else is kept as it is: APP0
          (JFIF), APP2 (ICC profile, MPF), APP14 (Adobe colour transform),
          other APPn, COM, the tables, frame and scan headers and the
          entropy-coded data. Segments between the scans of a progressive
          JPEG are walked too. Bytes after EOI are not sent: that is where
          phones append secondary images (each with its own EXIF) and
          motion-photo video.
    PNG   drops eXIf, tEXt, iTXt and zTXt chunks. Every other chunk is
          copied whole, its length and CRC untouched (removing a whole
          chunk changes no other chunk's CRC). Bytes after IEND are not sent.
    other returned unchanged (the app stores only JPEG and PNG images).

Malformed input never raises. When the structure stops making sense
(a bad marker, a length that runs past the end, a truncated file) the
rest of the file from that point is copied verbatim: the output is the
original minus whatever metadata was already removed, so it is never
worse than the original and a decoder sees the same broken tail.

Cost: one linear pass. Header segments are walked by length; scan data is
searched with bytes.find for 0xFF, so the Python loop runs about once per
256 bytes of compressed data."""

JPEG_SOI = b"\xff\xd8"
PNG_SIG = b"\x89PNG\r\n\x1a\n"

JPEG_DROP = frozenset((0xE1, 0xED))                  # APP1, APP13
PNG_DROP = frozenset((b"eXIf", b"tEXt", b"iTXt", b"zTXt"))

_STANDALONE = frozenset([0x01] + list(range(0xD0, 0xD8)))  # TEM, RST0-7: no length field


def strip(data):
    """The image with its metadata segments removed; `data` itself when the
    format is not JPEG/PNG or nothing was removed."""
    if data.startswith(JPEG_SOI):
        out = strip_jpeg(data)
    elif data.startswith(PNG_SIG):
        out = strip_png(data)
    else:
        return data
    return data if out == data else out


def strip_jpeg(data):
    n = len(data)
    out = [JPEG_SOI]
    i = 2
    while i < n:
        if data[i] != 0xFF:
            break                                      # not at a marker: malformed
        j = i
        while j < n and data[j] == 0xFF:               # fill bytes before a marker
            j += 1
        if j >= n:
            break
        m = data[j]
        if m == 0xD9:                                  # EOI: done; trailing bytes are not sent
            out.append(data[i:j + 1])
            return b"".join(out)
        if m in _STANDALONE:
            out.append(data[i:j + 1])
            i = j + 1
            continue
        if m == 0x00 or m == 0xD8 or j + 2 >= n:
            break
        seg_end = j + 1 + ((data[j + 1] << 8) | data[j + 2])
        if seg_end - (j + 1) < 2 or seg_end > n:
            break                                      # bad or truncated length
        if m not in JPEG_DROP:
            out.append(data[i:seg_end])
        i = seg_end
        if m == 0xDA:                                  # SOS: entropy-coded data up to the next marker
            k = i
            while True:
                k = data.find(b"\xff", k)
                if k < 0 or k + 1 >= n:
                    k = -1
                    break
                nxt = data[k + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:  # stuffed byte or restart marker
                    k += 2
                elif nxt == 0xFF:                       # fill byte: the marker starts later
                    k += 1
                else:
                    break
            if k < 0:
                break                                  # truncated scan: rest copied below
            out.append(data[i:k])
            i = k
    out.append(data[i:])                               # malformed or truncated: the rest as it is
    return b"".join(out)


def strip_png(data):
    n = len(data)
    out = [PNG_SIG]
    i = len(PNG_SIG)
    while i + 12 <= n:
        length = int.from_bytes(data[i:i + 4], "big")
        ctype = data[i + 4:i + 8]
        end = i + 12 + length
        if length > 0x7FFFFFFF or end > n:
            break                                      # bad or truncated chunk
        if ctype not in PNG_DROP:
            out.append(data[i:end])
        i = end
        if ctype == b"IEND":
            return b"".join(out)                       # trailing bytes are not sent
    out.append(data[i:])
    return b"".join(out)
