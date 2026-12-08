"""Share-link photos go out without metadata (audit L3); stored photos and
signed-in reads keep every byte.

Every image here is synthetic and every coordinate, device and name is
fictional. Nothing reaches the network."""

import io
import os
import struct
import unittest
import zlib

from tests.test_sharelink import ShareBase
from wanderlost import imgmeta

# -- synthetic images -------------------------------------------------------------

FAKE_DEVICE = b"FictionalCam Z9"
FAKE_XMP = b"PlantedXmpCreatorFictional"
FAKE_IPTC = b"PlantedIptcByline"
FAKE_TEXT = b"PlantedPngTextFictional"
FAKE_ITXT = b"PlantedPngITxt"
# GPS 12 deg 34' 56" N, 65 deg 43' 21" W, as the EXIF rationals encode them.
GPS_LAT = struct.pack(">6I", 12, 1, 34, 1, 56, 1)
GPS_LNG = struct.pack(">6I", 65, 1, 43, 1, 21, 1)


def _seg(marker, payload):
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def _exif():
    """A big-endian TIFF block: IFD0 with Make and a GPS IFD pointer, and a
    GPS IFD with latitude/longitude and their refs."""
    # Layout: header(8) | IFD0 at 8: 2 entries | GPS IFD | data
    ifd0_off = 8
    ifd0_len = 2 + 2 * 12 + 4
    gps_off = ifd0_off + ifd0_len
    gps_len = 2 + 4 * 12 + 4
    data_off = gps_off + gps_len
    make = FAKE_DEVICE + b"\x00"
    make_off, lat_off = data_off, data_off + len(make)
    lng_off = lat_off + 24
    ifd0 = struct.pack(">H", 2)
    ifd0 += struct.pack(">HHII", 0x010F, 2, len(make), make_off)        # Make
    ifd0 += struct.pack(">HHII", 0x8825, 4, 1, gps_off)                 # GPSInfo
    ifd0 += struct.pack(">I", 0)
    gps = struct.pack(">H", 4)
    gps += struct.pack(">HHI", 1, 2, 2) + b"N\x00\x00\x00"              # GPSLatitudeRef
    gps += struct.pack(">HHII", 2, 5, 3, lat_off)                       # GPSLatitude
    gps += struct.pack(">HHI", 3, 2, 2) + b"W\x00\x00\x00"              # GPSLongitudeRef
    gps += struct.pack(">HHII", 4, 5, 3, lng_off)                       # GPSLongitude
    gps += struct.pack(">I", 0)
    return b"Exif\x00\x00" + b"MM\x00\x2a" + struct.pack(">I", ifd0_off) + ifd0 + gps + make + GPS_LAT + GPS_LNG


def jpeg(width=7, height=5, meta=True, trailing=b""):
    """A structurally complete baseline JPEG (SOI, APPn, DQT, SOF0, DHT, SOS,
    scan data with a stuffed 0xFF00 and a restart marker, EOI). Returns
    (bytes, kept) where kept is the same file without APP1/APP13/trailer,
    built independently of the stripper."""
    soi = b"\xff\xd8"
    app0 = _seg(0xE0, b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00")
    app1_exif = _seg(0xE1, _exif())
    app1_xmp = _seg(0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><dc:creator>" + FAKE_XMP
                    + b"</dc:creator><exif:GPSLatitude>12,34.9N</exif:GPSLatitude></x:xmpmeta>")
    app13 = _seg(0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x14\x1c\x02P\x00\x11" + FAKE_IPTC)
    app2 = _seg(0xE2, b"ICC_PROFILE\x00\x01\x01" + b"fictional-icc")
    com = _seg(0xFE, b"plain comment kept")
    dqt = _seg(0xDB, b"\x00" + bytes(range(1, 65)))
    sof = _seg(0xC0, b"\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\x00")
    dht = _seg(0xC4, b"\x00" + b"\x01" + b"\x00" * 15 + b"\x00")
    sos = _seg(0xDA, b"\x01\x01\x00\x00\x3f\x00")
    scan = b"\x12\x34\xff\x00\x56\xff\xd0\x78\x9a\xff\xff\xd9"[:-2]  # stuffed FF, RST0, then a fill byte
    eoi = b"\xff\xd9"
    head = [soi, app0] + ([app1_exif, app1_xmp, app13] if meta else []) + [app2, com, dqt, sof, dht, sos]
    full = b"".join(head) + scan + eoi + trailing
    kept = b"".join([soi, app0, app2, com, dqt, sof, dht, sos]) + scan + eoi
    return full, kept


def _chunk(ctype, data):
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)


def png(width=3, height=2, meta=True):
    """A real, decodable RGB PNG with eXIf, tEXt, iTXt and zTXt chunks
    (when meta) around the image chunks, plus gAMA, which is kept."""
    raw = b"".join(b"\x00" + bytes([(x * 40 + y * 90) % 256 for x in range(width * 3)]) for y in range(height))
    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    gama = _chunk(b"gAMA", struct.pack(">I", 45455))
    exif = _chunk(b"eXIf", _exif()[6:])
    text = _chunk(b"tEXt", b"Comment\x00" + FAKE_TEXT)
    itxt = _chunk(b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + FAKE_XMP)
    ztxt = _chunk(b"zTXt", b"Author\x00\x00" + zlib.compress(FAKE_ITXT))
    idat = _chunk(b"IDAT", zlib.compress(raw))
    iend = _chunk(b"IEND", b"")
    sig = imgmeta.PNG_SIG
    full = sig + ihdr + gama + ((exif + text) if meta else b"") + idat + ((itxt + ztxt) if meta else b"") + iend
    kept = sig + ihdr + gama + idat + iend
    return full, kept, raw


PLANTED = (b"Exif\x00\x00", FAKE_DEVICE, FAKE_XMP, FAKE_IPTC, FAKE_TEXT, b"http://ns.adobe.com/xap", b"8BIM",
           b"Photoshop 3.0", GPS_LAT, GPS_LNG, b"GPSLatitude", b"eXIf", b"tEXt", b"iTXt", b"zTXt")


# -- header reads (the decoder's view of the file) -----------------------------------

def jpeg_size(data):
    """(width, height) from the SOF0 header, walking segments by length."""
    assert data[:2] == b"\xff\xd8"
    i = 2
    while i < len(data):
        assert data[i] == 0xFF, i
        m = data[i + 1]
        n = struct.unpack(">H", data[i + 2:i + 4])[0]
        if m in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + n
    raise AssertionError("no SOF")


def png_decode(data):
    """(width, height, raw scanlines), checking every chunk's length and CRC."""
    assert data.startswith(imgmeta.PNG_SIG)
    i, idat, size = 8, b"", None
    while True:
        n = struct.unpack(">I", data[i:i + 4])[0]
        ctype, body = data[i + 4:i + 8], data[i + 8:i + 8 + n]
        crc = struct.unpack(">I", data[i + 8 + n:i + 12 + n])[0]
        assert crc == zlib.crc32(ctype + body) & 0xFFFFFFFF, ctype
        if ctype == b"IHDR":
            size = struct.unpack(">II", body[:8])
        elif ctype == b"IDAT":
            idat += body
        i += 12 + n
        if ctype == b"IEND":
            assert i == len(data)
            return size[0], size[1], zlib.decompress(idat)


def assert_clean(test, data):
    for needle in PLANTED:
        test.assertNotIn(needle, data, needle)


# -- units -------------------------------------------------------------------------

class StripUnitTests(unittest.TestCase):
    def test_jpeg_drops_app1_app13_keeps_everything_else(self):
        full, kept = jpeg()
        out = imgmeta.strip(full)
        self.assertEqual(out, kept)
        assert_clean(self, out)
        self.assertEqual(jpeg_size(out), (7, 5))
        self.assertIn(b"JFIF", out)
        self.assertIn(b"ICC_PROFILE", out)
        self.assertIn(b"plain comment kept", out)

    def test_jpeg_trailing_data_after_eoi_is_not_sent(self):
        full, kept = jpeg(trailing=b"\xff\xd8\xff\xe1secondary " + FAKE_DEVICE)
        self.assertEqual(imgmeta.strip(full), kept)

    def test_jpeg_without_metadata_is_unchanged(self):
        full, kept = jpeg(meta=False)
        self.assertEqual(full, kept)
        self.assertIs(imgmeta.strip(full), full)

    def test_png_drops_text_and_exif_chunks(self):
        full, kept, raw = png()
        out = imgmeta.strip(full)
        self.assertEqual(out, kept)
        assert_clean(self, out)
        self.assertEqual(png_decode(out), (3, 2, raw))
        self.assertIn(b"gAMA", out)

    def test_png_without_metadata_is_unchanged(self):
        full, kept, _ = png(meta=False)
        self.assertEqual(full, kept)
        self.assertIs(imgmeta.strip(full), full)

    def test_other_formats_pass_through(self):
        for data in (b"", b"GIF89a" + b"\x00" * 20, b"RIFF\x00\x00\x00\x00WEBPVP8 ", b"\xff", b"\xff\xd8",
                     b"\x89PNG\r\n\x1a\n"):
            self.assertIs(imgmeta.strip(data), data)

    def test_malformed_never_raises_and_never_adds_bytes(self):
        full, _ = jpeg()
        pfull, _, _ = png()
        cases = []
        for src in (full, pfull):
            cases += [src[:k] for k in range(len(src))]
        cases += [full[:2] + b"\x00garbage" + full[2:],                 # not a marker after SOI
                  full[:4] + b"\xff\xff" + full[6:],                    # APP0 length runs off the end
                  full[:4] + b"\x00\x01" + full[6:],                    # length below 2
                  pfull[:8] + b"\xff\xff\xff\xff" + pfull[12:]]         # PNG chunk length too large
        for data in cases:
            out = imgmeta.strip(data)
            self.assertIsInstance(out, bytes)
            self.assertLessEqual(len(out), len(data))

    def test_truncated_after_metadata_still_strips(self):
        """A file cut off in its scan data: the metadata already passed is
        still removed, the broken tail is copied as it is."""
        full, kept = jpeg()
        cut = full[:-4]
        out = imgmeta.strip(cut)
        assert_clean(self, out)
        self.assertEqual(out, kept[:-4])
        pfull, pkept, _ = png()
        out = imgmeta.strip(pfull[:-20])
        self.assertNotIn(FAKE_TEXT, out)
        self.assertNotIn(b"eXIf", out)

    def test_progressive_scans_are_walked(self):
        """A segment between two scans (as in a progressive JPEG) is seen:
        an APP1 there is dropped, a DHT there is kept."""
        full, kept = jpeg(meta=False)
        eoi = len(full) - 2
        extra_dht = _seg(0xC4, b"\x10" + b"\x01" + b"\x00" * 15 + b"\x00")
        extra_sos = _seg(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x01\x02\xff\x00"
        bad = _seg(0xE1, b"Exif\x00\x00" + FAKE_DEVICE)
        src = full[:eoi] + bad + extra_dht + extra_sos + full[eoi:]
        self.assertEqual(imgmeta.strip(src), full[:eoi] + extra_dht + extra_sos + full[eoi:])

    @unittest.skipUnless(__import__("importlib").util.find_spec("PIL"), "Pillow not installed (optional check)")
    def test_real_encoder_jpeg_decodes_identically(self):
        """With Pillow present (a test-only extra, never an app dependency):
        a real encoded JPEG carrying EXIF GPS decodes to the same pixels after
        stripping."""
        from PIL import Image
        img = Image.new("RGB", (40, 24))
        img.putdata([((x * 6) % 256, (y * 10) % 256, 128) for y in range(24) for x in range(40)])
        exif = Image.Exif()
        exif[0x010F] = FAKE_DEVICE.decode()
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90, exif=exif.tobytes(), progressive=True)
        full = buf.getvalue()
        self.assertIn(FAKE_DEVICE, full)
        out = imgmeta.strip(full)
        self.assertNotIn(FAKE_DEVICE, out)
        self.assertNotIn(b"Exif\x00\x00", out)
        a, b = Image.open(io.BytesIO(full)), Image.open(io.BytesIO(out))
        self.assertEqual(a.size, b.size)
        self.assertEqual(a.tobytes(), b.tobytes())


# -- over HTTP -----------------------------------------------------------------------

class SharePathStripTests(ShareBase):
    def setUp(self):
        super().setUp()
        self.jfull, self.jkept = jpeg()
        self.pfull, self.pkept, self.praw = png()
        self.geo_cover = self.upload("cover", "trip", "geo-cover.jpg", self.jfull)["item"]["file"]
        self.geo_png = self.upload("photo", self.entry["id"], "geo-pier.png", self.pfull)["item"]["file"]
        self.plain_jpg = self.upload("photo", self.entry["id"], "plain.jpg", jpeg(meta=False)[0])["item"]["file"]
        self.token = self.mint()["token"]

    def stored(self, rel):
        with open(os.path.join(self.dir, "trips", self.slug, rel), "rb") as f:
            return f.read()

    def shared_img(self, rel):
        s, body, r = self.get("/s/%s/img/%s" % (self.token, rel.split("/", 1)[1]))
        self.assertEqual(s, 200, rel)
        return body, r

    def authed(self, rel):
        s, body, r = self.call(self.vi, "GET", "/files/%s/%s" % (self.slug, rel), raw=True)
        self.assertEqual(s, 200, rel)
        return body

    def test_upload_stores_originals_untouched(self):
        self.assertEqual(self.stored(self.geo_cover), self.jfull)
        self.assertEqual(self.stored(self.geo_png), self.pfull)

    def test_share_jpeg_cover_is_stripped_and_valid(self):
        body, r = self.shared_img(self.geo_cover)
        self.assertEqual(r.getheader("Content-Type"), "image/jpeg")
        self.assertEqual(int(r.getheader("Content-Length")), len(body))
        assert_clean(self, body)
        self.assertEqual(body, self.jkept)
        self.assertEqual(jpeg_size(body), (7, 5))
        # The stored file is still the original afterwards.
        self.assertEqual(self.stored(self.geo_cover), self.jfull)

    def test_share_png_entry_photo_is_stripped_and_valid(self):
        body, r = self.shared_img(self.geo_png)
        self.assertEqual(r.getheader("Content-Type"), "image/png")
        assert_clean(self, body)
        self.assertEqual(png_decode(body), (3, 2, self.praw))

    def test_head_matches_stripped_length(self):
        rel = self.geo_cover.split("/", 1)[1]
        s, body, r = self.srv.request("HEAD", "/s/%s/img/%s" % (self.token, rel), raw=True)
        self.assertEqual((s, body), (200, b""))
        self.assertEqual(int(r.getheader("Content-Length")), len(self.jkept))

    def test_signed_in_reads_are_byte_identical(self):
        for rel, data in ((self.geo_cover, self.jfull), (self.geo_png, self.pfull)):
            self.assertEqual(self.authed(rel), data)
            self.assertEqual(self.stored(rel), data)

    def test_photo_without_metadata_is_unchanged_both_ways(self):
        plain = jpeg(meta=False)[0]
        self.assertEqual(self.shared_img(self.plain_jpg)[0], plain)
        self.assertEqual(self.authed(self.plain_jpg), plain)

    def test_malformed_photo_is_served_not_500(self):
        full, _ = jpeg()
        broken = full[:2] + full[2:4] + b"\xff\xf0" + full[6:60]  # APP0 length runs off the end
        rel = self.upload("photo", self.entry["id"], "broken.jpg", broken)["item"]["file"]
        body, _ = self.shared_img(rel)
        self.assertEqual(body, broken)
        self.assertEqual(self.authed(rel), broken)
        truncated = full[:-6]
        rel = self.upload("photo", self.entry["id"], "cut.jpg", truncated)["item"]["file"]
        body, _ = self.shared_img(rel)
        assert_clean(self, body)
        self.assertEqual(self.authed(rel), truncated)


if __name__ == "__main__":
    unittest.main()
