#!/usr/bin/env python3
"""Regression audit for justinchill.com (static GitHub Pages site).

Run from the repo root:

    python3 scripts/audit.py             # exit 1 on any finding
    python3 scripts/audit.py --warn-only # print findings, exit 0

Checks, per root *.html page:
  * every <script type="application/ld+json"> block parses as JSON
  * every JSON-LD node typed Dataset has creator/funder values whose @type is
    exactly Person or Organization (Google rejects other types there)
  * every <img> with a relative local src points to an existing file
  * every <img> has an alt attribute (empty alt is fine)
  * local file references match the file's letter case exactly: <img>,
    <script>, <link>, <source>, <video>/<audio>, CSS url() in <style> blocks
    and style attributes, and imgs/, data/, fonts/ or js/ paths quoted in
    inline scripts (GitHub Pages is case-sensitive; macOS is not, so a
    mismatch works locally and breaks on the live site)
  * every page with <meta name="robots" content="all"> has a canonical link
    and a meta description
  * external scripts from cdn.jsdelivr.net/npm/ or unpkg.com/ pin a full
    x.y.z version (not bare, not @latest, not major-only)
Plus the same letter-case check on url() references in style.css, and
sitemap.xml consistency in both directions.

Standard library only. Output is one line per finding: "file: message".
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

SITE_ORIGIN = "https://justinchill.com/"
SITEMAP = Path("sitemap.xml")
# Root pages that must never be in the sitemap, even if they look indexable.
SITEMAP_EXCLUDE = {"404.html", "blank.html", "index 2026.html"}
ALLOWED_PARTY_TYPES = {"Person", "Organization"}
CDN_RE = re.compile(
    r"^(?:https?:)?//(?:cdn\.jsdelivr\.net/npm|unpkg\.com)/"
    r"(?P<pkg>(?:@[^/@]+/)?[^/@]+)"  # name or @scope/name
    r"(?:@(?P<ver>[^/]+))?"  # optional @version
    r"(?P<rest>/.*)?$"
)
PINNED_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.+-]+)?$")
CSS_URL_RE = re.compile(r"""url\(\s*["']?([^"')\s]+)""")
# Site file paths quoted in inline JavaScript, e.g. d3.csv("data/x.csv") or src: "./imgs/x.svg".
# Template literals with ${...} are skipped: their final name isn't known until run time.
SCRIPT_PATH_RE = re.compile(r"""["'`]((?:\./)?(?:imgs|data|fonts|js)/[^"'`$\s]+\.[A-Za-z0-9]+)["'`]""")
# Tags whose src/href attributes name a local file (besides <img>, which has its own checks).
REF_ATTRS = {"script": ("src",), "link": ("href",), "source": ("src",), "video": ("src", "poster"),
             "audio": ("src",), "track": ("src",), "embed": ("src",), "object": ("data",)}


class PageParser(HTMLParser):
    """Collects the handful of tags the audit cares about."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.imgs: list[tuple[int, dict[str, str | None]]] = []
        self.metas: list[dict[str, str | None]] = []
        self.links: list[dict[str, str | None]] = []
        self.scripts: list[dict[str, str | None]] = []
        self.jsonld: list[tuple[int, str]] = []
        # (line, what, path) for every other local file reference, checked for letter case
        self.refs: list[tuple[int, str, str]] = []
        self._block: tuple[str, int, bool] | None = None  # (tag, line, is_jsonld)
        self._block_buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): v for k, v in attrs}
        line = self.getpos()[0]
        if tag == "img":
            self.imgs.append((line, a))
        elif tag == "meta":
            self.metas.append(a)
        elif tag == "link":
            self.links.append(a)
        elif tag == "script":
            self.scripts.append(a)
            if not a.get("src"):
                is_ld = (a.get("type") or "").strip().lower() == "application/ld+json"
                self._block = ("script", line, is_ld)
                self._block_buf = []
        elif tag == "style":
            self._block = ("style", line, False)
            self._block_buf = []
        for attr in REF_ATTRS.get(tag, ()):
            if a.get(attr):
                self.refs.append((line, f"<{tag}> {attr}", a[attr]))
        if a.get("style"):
            for m in CSS_URL_RE.finditer(a["style"]):
                self.refs.append((line, "style url()", m.group(1)))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        if self._block is not None:
            self._block_buf.append(data)

    def handle_endtag(self, tag):
        if self._block is None or tag != self._block[0]:
            return
        kind, start, is_ld = self._block
        text = "".join(self._block_buf)
        self._block = None
        self._block_buf = []
        if is_ld:
            self.jsonld.append((start, text))
            return
        pattern = CSS_URL_RE if kind == "style" else SCRIPT_PATH_RE
        what = "CSS url()" if kind == "style" else "script path"
        for m in pattern.finditer(text):
            self.refs.append((start + text.count("\n", 0, m.start()), what, m.group(1)))


def meta_value(metas, name: str) -> str | None:
    for m in metas:
        if (m.get("name") or "").strip().lower() == name:
            return m.get("content")
    return None


def is_indexable(path: Path, metas) -> bool:
    if path.name in SITEMAP_EXCLUDE:
        return False
    robots = (meta_value(metas, "robots") or "").lower()
    return "noindex" not in robots


def types_of(node: dict) -> list[str]:
    t = node.get("@type")
    if isinstance(t, str):
        return [t]
    if isinstance(t, list):
        return [x for x in t if isinstance(x, str)]
    return []


def walk_jsonld(obj, visit):
    """Depth-first visit of every dict in a parsed JSON-LD document."""
    if isinstance(obj, dict):
        visit(obj)
        for v in obj.values():
            walk_jsonld(v, visit)
    elif isinstance(obj, list):
        for v in obj:
            walk_jsonld(v, visit)


def check_dataset_parties(node: dict, line: int, report) -> None:
    if "Dataset" not in types_of(node):
        return
    label = node.get("name") or node.get("@id") or "unnamed Dataset"
    for field in ("creator", "funder"):
        if field not in node:
            continue
        values = node[field]
        if not isinstance(values, list):
            values = [values]
        for v in values:
            if not isinstance(v, dict):
                report(
                    f"line {line}: Dataset '{label}' {field} must be an object "
                    f"with @type Person or Organization, got {json.dumps(v)}"
                )
                continue
            t = v.get("@type")
            if t not in ALLOWED_PARTY_TYPES:
                report(
                    f"line {line}: Dataset '{label}' {field}.@type is "
                    f"{json.dumps(t)}; must be exactly Person or Organization"
                )


def local_src_path(src: str) -> str | None:
    """Return a filesystem-relative path for a local src, or None if external."""
    s = src.strip()
    if not s or s.startswith(("http://", "https://", "//", "data:", "blob:")):
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", s):  # any other scheme
        return None
    s = s.split("#", 1)[0].split("?", 1)[0]
    s = urllib.parse.unquote(s)
    return s.lstrip("/") if s else None


_DIR_NAMES: dict[str, list[str]] = {}


def _names_in(directory: str) -> list[str]:
    if directory not in _DIR_NAMES:
        try:
            _DIR_NAMES[directory] = os.listdir(directory)
        except OSError:
            _DIR_NAMES[directory] = []
    return _DIR_NAMES[directory]


def spelled_on_disk(rel: str, base: Path) -> str | None:
    """How a path relative to `base` is spelled on disk, matching letter case loosely.

    Returns None when nothing matches in any case. Reads directory listings rather
    than asking the filesystem, so it behaves the same on case-insensitive macOS
    and case-sensitive Linux.
    """
    norm = os.path.normpath(rel)
    if norm.startswith(".."):
        return None  # outside the site
    current = str(base)
    spelled: list[str] = []
    for part in Path(norm).parts:
        names = _names_in(current)
        if part not in names:
            folded = [n for n in names if n.lower() == part.lower()]
            if not folded:
                return None
            part = folded[0]
        spelled.append(part)
        current = os.path.join(current, part)
    return "/".join(spelled)


def case_mismatch(ref: str, base: Path) -> str | None:
    """If `ref` names a local file that exists only under different letter case,
    return the on-disk spelling; otherwise None (fine, external, or missing)."""
    rel = local_src_path(ref)
    if rel is None:
        return None
    actual = spelled_on_disk(rel, base)
    if actual is None or actual == Path(os.path.normpath(rel)).as_posix():
        return None
    return actual


def check_cdn_pin(src: str) -> str | None:
    m = CDN_RE.match(src.strip())
    if not m:
        return None
    ver = m.group("ver")
    if ver is None:
        return f"unpinned CDN script {src} (add @x.y.z)"
    if ver.lower() == "latest":
        return f"CDN script {src} uses @latest; pin @x.y.z"
    if not PINNED_RE.match(ver):
        return f"CDN script {src} pins @{ver}; pin a full @x.y.z version"
    return None


def audit_page(path: Path, findings: list[str]) -> bool:
    """Audit one page. Returns whether it is indexable (for the sitemap check)."""

    def report(msg: str) -> None:
        findings.append(f"{path}: {msg}")

    text = path.read_text(encoding="utf-8", errors="replace")
    p = PageParser()
    try:
        p.feed(text)
        p.close()
    except Exception as e:  # pragma: no cover - html.parser is very lenient
        report(f"HTML parse error: {e}")
        return False

    # JSON-LD
    for line, raw in p.jsonld:
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as e:
            report(f"line {line}: JSON-LD does not parse: {e.msg} (line {e.lineno} col {e.colno} of block)")
            continue
        walk_jsonld(doc, lambda node: check_dataset_parties(node, line, report))

    # Images
    for line, a in p.imgs:
        if "alt" not in a:
            report(f"line {line}: <img src=\"{a.get('src') or ''}\"> has no alt attribute")
        src = a.get("src")
        if src:
            rel = local_src_path(src)
            if rel is not None:
                target = path.parent / rel
                if not target.is_file():
                    report(f"line {line}: <img> src {src!r} does not exist")
                else:
                    p.refs.append((line, "<img> src", src))

    # Letter case of local file references (GitHub Pages is case-sensitive)
    for line, what, ref in p.refs:
        actual = case_mismatch(ref, path.parent)
        if actual:
            report(f"line {line}: {what} {ref!r} differs in letter case from the file on disk, {actual!r}")

    # Indexable-page head requirements
    robots = (meta_value(p.metas, "robots") or "").strip().lower()
    if robots == "all":
        has_canonical = any(
            (l.get("rel") or "").strip().lower() == "canonical" and l.get("href")
            for l in p.links
        )
        if not has_canonical:
            report('robots=all page is missing <link rel="canonical">')
        if not (meta_value(p.metas, "description") or "").strip():
            report('robots=all page is missing <meta name="description">')

    # CDN pins
    for a in p.scripts:
        src = a.get("src")
        if src:
            msg = check_cdn_pin(src)
            if msg:
                report(msg)

    return is_indexable(path, p.metas)


def audit_stylesheet(path: Path, findings: list[str]) -> None:
    """Letter-case check for url() references in a stylesheet."""
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    for m in CSS_URL_RE.finditer(text):
        actual = case_mismatch(m.group(1), path.parent)
        if actual:
            line = text.count("\n", 0, m.start()) + 1
            findings.append(f"{path}: line {line}: url() {m.group(1)!r} differs in letter case "
                            f"from the file on disk, {actual!r}")


def audit_sitemap(indexable: set[str], findings: list[str]) -> None:
    def report(msg: str) -> None:
        findings.append(f"{SITEMAP}: {msg}")

    if not SITEMAP.is_file():
        report("file is missing")
        return
    try:
        root = ET.parse(SITEMAP).getroot()
    except ET.ParseError as e:
        report(f"XML does not parse: {e}")
        return

    in_sitemap: set[str] = set()
    for loc in root.iter():
        if not loc.tag.endswith("}loc") and loc.tag != "loc":
            continue
        url = (loc.text or "").strip()
        if not url.startswith(SITE_ORIGIN):
            report(f"<loc>{url}</loc> is not under {SITE_ORIGIN}")
            continue
        rel = urllib.parse.unquote(url[len(SITE_ORIGIN):])
        rel = rel or "index.html"
        if rel in in_sitemap:
            report(f"<loc>{url}</loc> is listed more than once")
        in_sitemap.add(rel)
        if not Path(rel).is_file():
            report(f"<loc>{url}</loc> points to a file that does not exist")
        elif "/" not in rel and rel.endswith(".html") and rel not in indexable:
            report(f"<loc>{url}</loc> is a noindex or excluded page")

    for name in sorted(indexable, key=str.lower):
        if name not in in_sitemap:
            report(f"indexable page {name} is missing from the sitemap")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--warn-only", action="store_true", help="print findings but exit 0")
    args = ap.parse_args(argv)

    if not Path("index.html").is_file():
        print("audit.py: run this from the repo root (index.html not found)", file=sys.stderr)
        return 2

    findings: list[str] = []
    indexable: set[str] = set()
    pages = sorted(Path(".").glob("*.html"), key=lambda p: p.name.lower())
    for page in pages:
        if audit_page(page, findings):
            indexable.add(page.name)
    audit_stylesheet(Path("style.css"), findings)
    audit_sitemap(indexable, findings)

    for line in findings:
        print(line)
    n = len(findings)
    print(
        f"audit: {len(pages)} pages checked, {n} finding{'s' if n != 1 else ''}"
        + (" (warn-only)" if args.warn_only and n else ""),
        file=sys.stderr,
    )
    if n and not args.warn_only:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
