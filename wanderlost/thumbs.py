"""Photo thumbnails for grids (optimisation O2), standard library only.

Originals are never changed: a thumbnail is a DERIVATIVE, made on first
request and kept in DATA_DIR/cache/thumbs/<slug>/, never in the trip folder
(so it is not exported, and the original stays byte for byte as stored).

What a thumbnail is. The standard library cannot decode or resize JPEG or
PNG pixels, so nothing is re-encoded. Instead, most camera and phone JPEGs
carry a small ready-made JPEG preview inside their EXIF block (IFD1, about
160x120: the size the EXIF/DCF standard recommends). That preview is cut
out byte for byte, its own metadata segments removed (imgmeta.strip), and
the original's orientation re-attached as a one-tag EXIF block so it shows
the same way up. 160 px covers the app's 72x54 grid at 2x pixel density and
the share page's 160x110 tiles at 1x. A preview is used only when it is a
JPEG at least MIN_EDGE px on its long edge whose shape matches the photo's
(within ASPECT_TOLERANCE, so a letterboxed or stale preview of a since-
cropped photo is refused). Everything else (PNG, JPEGs without a preview,
or a preview that fails a check) has no thumbnail: the caller sends the
original, exactly as before.

Cache rule. A cached file is named <hash of the photo's path>-<hash of
the original's stamp>, the stamp being (inode, size, mtime_ns, ctime_ns) as
in the trip parse cache, so a changed or replaced original never matches an
old thumbnail and gets a new one; the old one is deleted then. "No
thumbnail" is cached too (an empty .none file), so the original is not
re-parsed on every request. Removing a photo (Store.remove_files) or a
trip (Store.delete_trip) removes its cached thumbnails as well.
"""
import hashlib
import os
import shutil
import struct
import tempfile

from . import imgmeta

MIN_EDGE = 96            # px: a smaller preview would blur at the grid's 2x
ASPECT_TOLERANCE = 0.08  # relative difference allowed between the shapes
HEAD_BYTES = 1 << 20     # EXIF and the frame header sit near the start
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}  # SOFn (not DHT, JPG, DAC)


# ---------------------------------------------------------------------------
# Reading the embedded preview
# ---------------------------------------------------------------------------

def _segments(data):
    """(marker, payload start, payload end) for each header segment of a
    JPEG, up to the first scan. Stops quietly at anything malformed."""
    if not data.startswith(b"\xff\xd8"):
        return
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return
        m = data[i + 1]
        if m == 0xFF:            # fill byte
            i += 1
            continue
        if m == 0xD9 or m == 0xDA:  # EOI, SOS: no more header segments
            return
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        ln = struct.unpack(">H", data[i + 2:i + 4])[0]
        if ln < 2 or i + 2 + ln > n:
            return
        yield m, i + 4, i + 2 + ln
        i += 2 + ln


def jpeg_size(data):
    """(width, height) from the first frame header, or None."""
    for m, a, b in _segments(data):
        if m in _SOF and b - a >= 5:
            h, w = struct.unpack(">HH", data[a + 1:a + 5])
            return (w, h) if w and h else None
    return None


def _ifd(tiff, off, end):
    """{tag: (type, count, value-or-offset field bytes)} of one IFD, and
    the next IFD's offset."""
    if off < 8 or off + 2 > len(tiff):
        return {}, 0
    count = struct.unpack(end + "H", tiff[off:off + 2])[0]
    tags = {}
    p = off + 2
    for _ in range(count):
        if p + 12 > len(tiff):
            return tags, 0
        tag, typ, cnt = struct.unpack(end + "HHI", tiff[p:p + 8])
        tags[tag] = (typ, cnt, tiff[p + 8:p + 12])
        p += 12
    nxt = struct.unpack(end + "I", tiff[p:p + 4])[0] if p + 4 <= len(tiff) else 0
    return tags, nxt


def _int(tags, tag, end):
    v = tags.get(tag)
    if not v or v[1] != 1:
        return None
    if v[0] == 3:   # SHORT
        return struct.unpack(end + "H", v[2][:2])[0]
    if v[0] == 4:   # LONG
        return struct.unpack(end + "I", v[2])[0]
    return None


def exif_preview(data):
    """(preview JPEG bytes, orientation 1-8) from the EXIF block, or None."""
    for m, a, b in _segments(data):
        if m != 0xE1 or data[a:a + 6] != b"Exif\x00\x00":
            continue
        tiff = data[a + 6:b]
        if tiff[:4] == b"II*\x00":
            end = "<"
        elif tiff[:4] == b"MM\x00*":
            end = ">"
        else:
            continue
        ifd0, nxt = _ifd(tiff, struct.unpack(end + "I", tiff[4:8])[0], end)
        orient = _int(ifd0, 0x0112, end)
        if not nxt:
            return None
        ifd1, _ = _ifd(tiff, nxt, end)
        comp = _int(ifd1, 0x0103, end)
        off, ln = _int(ifd1, 0x0201, end), _int(ifd1, 0x0202, end)
        if comp not in (None, 6) or not off or not ln or off + ln > len(tiff):
            return None
        return tiff[off:off + ln], orient if orient in range(1, 9) else 1
    return None


def orientation_app1(orient):
    """A minimal EXIF APP1 segment holding only the Orientation tag."""
    tiff = (b"MM\x00*" + struct.pack(">I", 8) + struct.pack(">H", 1)
            + struct.pack(">HHIHH", 0x0112, 3, 1, orient, 0) + struct.pack(">I", 0))
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def make_thumbnail(data):
    """The thumbnail of a stored image, or None when there is none to give
    (see the module notes). Never raises on malformed input."""
    try:
        main = jpeg_size(data)
        got = exif_preview(data) if main else None
        if not got:
            return None
        prev, orient = got
        size = jpeg_size(prev)
        if not prev.startswith(b"\xff\xd8") or b"\xff\xd9" not in prev[-64:] or not size:
            return None
        (pw, ph), (mw, mh) = size, main
        if max(pw, ph) < MIN_EDGE or pw * ph >= mw * mh:
            return None
        if abs(pw / ph - mw / mh) > ASPECT_TOLERANCE * (mw / mh):
            return None
        clean = imgmeta.strip(prev)
        if orient != 1:
            clean = clean[:2] + orientation_app1(orient) + clean[2:]
        return clean
    except (struct.error, ValueError, IndexError, ZeroDivisionError):
        return None


# ---------------------------------------------------------------------------
# The cache
# ---------------------------------------------------------------------------

def _h(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


class Thumbs:
    def __init__(self, data_dir):
        self.root = os.path.join(os.path.abspath(data_dir), "cache", "thumbs")

    def _dir(self, slug):
        return os.path.join(self.root, slug)

    def get(self, slug, rel, path):
        """(thumbnail bytes or None, etag) for the stored file at `path`
        (already checked by the caller: store.file_path, an image). The
        etag changes whenever the original's stamp does."""
        st = os.stat(path)
        stamp = "%d-%d-%d-%d" % (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        prefix, key = _h(rel), _h(rel + "\0" + stamp)
        base = os.path.join(self._dir(slug), "%s-%s" % (prefix, key))
        etag = '"t%s"' % key
        for suffix, empty in ((".jpg", False), (".none", True)):
            try:
                with open(base + suffix, "rb") as f:
                    return (None if empty else f.read()), etag
            except FileNotFoundError:
                pass
        with open(path, "rb") as f:
            head = f.read(HEAD_BYTES)
        thumb = make_thumbnail(head)
        self._save(slug, prefix, base + (".jpg" if thumb else ".none"), thumb or b"")
        return thumb, etag

    def _save(self, slug, prefix, target, body):
        """Write atomically (temp file, then rename), then drop older
        thumbnails of the same photo. A failed write only costs a redo."""
        d = self._dir(slug)
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".th-", dir=d)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(body)
                os.replace(tmp, target)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
            keep = os.path.basename(target)
            for name in os.listdir(d):
                if name.startswith(prefix + "-") and name != keep:
                    try:
                        os.unlink(os.path.join(d, name))
                    except OSError:
                        pass
        except OSError:
            pass

    def forget(self, slug, rel):
        """Remove the cached thumbnails of one photo."""
        prefix = _h(rel) + "-"
        try:
            names = os.listdir(self._dir(slug))
        except OSError:
            return
        for name in names:
            if name.startswith(prefix):
                try:
                    os.unlink(os.path.join(self._dir(slug), name))
                except OSError:
                    pass

    def forget_trip(self, slug):
        shutil.rmtree(self._dir(slug), ignore_errors=True)
