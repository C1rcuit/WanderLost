"""The static tree in memory: fingerprinted URLs, ETags and gzip.

Every file under static/ is read once (and again only when a file changes:
see Assets.current) and kept in memory with its strong ETag and, for text
types, a gzip copy made on first use (level 6). Images are never compressed.

Fingerprints are per DIRECTORY, not per file: a file's versioned URL is

    /static/v/<digest of its directory>/<path>

so the app's ES modules can keep importing each other by relative path
('./util.js' from /static/v/<d>/js/main.js stays inside /static/v/<d>/js/),
and MapLibre finds its worker next to itself. A change to any file in a
directory changes the URL of every file in it; the other directories keep
theirs (an app deploy does not make a phone download MapLibre again).

A versioned URL whose digest is current is answered with
Cache-Control: public, max-age=31536000, immutable. One whose digest is
NOT current (a page from before a deploy asking for an old file) gets the
current file with no-cache instead: never a 404, and never something a
cache may keep for a year under the wrong name. Plain /static/<path> URLs
still work, with no-cache and an ETag, so revalidation is a 304.
"""

import gzip
import hashlib
import mimetypes
import os
import posixpath
import re
import threading
import time

IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
# Text types worth compressing (images, fonts and archives are not).
COMPRESSIBLE = re.compile(r"^(text/|application/(javascript|json|manifest\+json|xml)|image/svg\+xml)")
GZIP_MIN = 1024  # smaller bodies gain nothing worth the CPU
STATIC_TYPES = {"manifest.json": "application/manifest+json"}
CHECK_EVERY = 1.0  # seconds between looks at the files' modification times
# Never given a versioned URL: the worker must keep its own fixed URL, and the
# shared-trip page's files are served under /s/_/ (sharelink.py).
UNVERSIONED = re.compile(r"(^|/)(sw\.js|LICENSE(\.txt)?)$|^share/")


def content_type(rel):
    ctype = STATIC_TYPES.get(os.path.basename(rel)) or mimetypes.guess_type(rel)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/manifest+json", "application/json"):
        ctype += "; charset=utf-8"
    return ctype


def accepts_gzip(header):
    """Does an Accept-Encoding header allow gzip? (q=0 refuses it.)"""
    for part in (header or "").lower().split(","):
        name, _, params = part.strip().partition(";")
        if name.strip() in ("gzip", "x-gzip", "*"):
            q = re.search(r"q=([0-9.]+)", params)
            try:
                return not q or float(q.group(1)) > 0
            except ValueError:
                return False
    return False


def gzip_bytes(body):
    # mtime=0: the same input always gives the same bytes (a stable ETag).
    return gzip.compress(body, compresslevel=6, mtime=0)


def etag_matches(header, etag):
    """If-None-Match against one strong ETag ("*" or a list)."""
    if not header:
        return False
    header = header.strip()
    if header == "*":
        return True
    return any(t.strip().removeprefix("W/") == etag for t in header.split(","))


class Asset:
    __slots__ = ("rel", "body", "ctype", "etag", "group", "_gz", "compressible")

    def __init__(self, rel, body, group):
        self.rel, self.body, self.group = rel, body, group
        self.ctype = content_type(rel)
        self.etag = '"%s"' % hashlib.sha256(body).hexdigest()[:20]
        self.compressible = bool(COMPRESSIBLE.match(self.ctype)) and len(body) >= GZIP_MIN
        self._gz = None

    def gzipped(self):
        """The gzip copy (made once), or None when compressing does not pay."""
        if not self.compressible:
            return None
        if self._gz is None:
            gz = gzip_bytes(self.body)
            self._gz = gz if len(gz) < len(self.body) else b""
        return self._gz or None


class Tree:
    """One snapshot of static/: rel -> Asset, and dir -> digest."""

    def __init__(self, root, stamp):
        self.root, self.stamp = root, stamp
        self.files, self.groups = {}, {}
        by_dir = {}
        for rel, full in walk(root):
            with open(full, "rb") as f:
                body = f.read()
            by_dir.setdefault(os.path.dirname(rel), []).append((rel, body))
        for d, items in by_dir.items():
            h = hashlib.sha256()
            for rel, body in sorted(items):
                h.update(rel.encode() + b"\0" + hashlib.sha256(body).digest())
            digest = h.hexdigest()[:12]
            self.groups[d] = digest
            for rel, body in items:
                self.files[rel] = Asset(rel, body, digest)

    def url(self, rel):
        """The versioned URL of a static file (plain /static/ for unknown or
        unversioned files)."""
        a = self.files.get(rel)
        if a is None or UNVERSIONED.search(rel):
            return "/static/" + rel
        return "/static/v/%s/%s" % (a.group, rel)

    def urls(self):
        """rel -> versioned URL for every versioned file (the page's asset map)."""
        return {rel: self.url(rel) for rel in sorted(self.files) if not UNVERSIONED.search(rel)}

    def lookup(self, path):
        """(asset, immutable) for a path below /static/, or (None, False)."""
        if path.startswith("v/"):
            _, digest, rel = (path.split("/", 2) + ["", ""])[:3]
            a = self.files.get(rel)
            if a is None or UNVERSIONED.search(rel):
                return None, False
            return a, a.group == digest
        return self.files.get(path), False

    def module_closure(self, entry):
        """An ES module and every module it imports STATICALLY (relative
        specifiers only), in load order: the files a page needs before the
        module runs. Dynamic import() calls are not followed (that is what
        makes them lazy)."""
        cache = self.__dict__.setdefault("_closures", {})
        if entry not in cache:
            seen, order = set(), []

            def visit(rel):
                if rel in seen or rel not in self.files:
                    return
                seen.add(rel)
                src = self.files[rel].body.decode("utf-8", "replace")
                for spec in STATIC_IMPORT.findall(strip_comments(src)):
                    if spec.startswith("."):
                        visit(posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec)))
                order.append(rel)

            visit(entry)
            cache[entry] = order
        return list(cache[entry])


# `import x from './a.js'`, `import './a.js'`, `export { y } from './a.js'`
# (never `import('./a.js')`, which is lazy).
STATIC_IMPORT = re.compile(r"""(?:^|[;\n}])\s*(?:import|export)\s*(?:[\w*{}\s,$]+?\s*from\s*)?['"]([^'"\n]+)['"]""")
COMMENTS = re.compile(r"/\*.*?\*/|(?<![:'\"\\])//[^\n]*", re.S)


def strip_comments(src):
    return COMMENTS.sub("", src)


def walk(root):
    for base, dirs, names in os.walk(root):
        dirs.sort()
        for n in sorted(names):
            full = os.path.join(base, n)
            if os.path.isfile(full):
                yield os.path.relpath(full, root).replace(os.sep, "/"), full


def stamp_of(root):
    """Cheap change detector: every file's path, size and mtime."""
    h = hashlib.sha256()
    for rel, full in walk(root):
        st = os.stat(full)
        h.update(("%s\0%d\0%d\n" % (rel, st.st_size, st.st_mtime_ns)).encode())
    return h.hexdigest()


class Assets:
    """The current Tree, rebuilt when the files on disk change (so a static
    edit goes live without a restart, as before the in-memory cache)."""

    def __init__(self, root):
        self.root = root
        self._lock = threading.Lock()
        self._tree = None
        self._checked = 0.0

    def current(self):
        now = time.monotonic()
        tree = self._tree
        if tree is not None and now - self._checked < CHECK_EVERY:
            return tree
        with self._lock:
            if self._tree is not None and now - self._checked < CHECK_EVERY:
                return self._tree
            stamp = stamp_of(self.root)
            if self._tree is None or self._tree.stamp != stamp or self._tree.root != self.root:
                self._tree = Tree(self.root, stamp)
            self._checked = time.monotonic()
            return self._tree


# href="/static/x" and src="/static/x" in HTML templates.
STATIC_REF = re.compile(r'((?:href|src)=")/static/([^"?#]+)(")')


def version_html(page, tree):
    """Point a page's /static/ links at their versioned URLs (the manifest
    keeps its plain URL: the installed app's identity is tied to it)."""
    def sub(m):
        rel = m.group(2)
        if rel == "manifest.json" or rel not in tree.files:
            return m.group(0)
        return m.group(1) + tree.url(rel) + m.group(3)
    return STATIC_REF.sub(sub, page)
