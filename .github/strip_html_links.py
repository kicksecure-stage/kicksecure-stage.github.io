#!/usr/bin/python3 -IBu
"""Remove `.html` from the page links of a built tree, in place.

The repository's page links name real files (`../Dev/Foo.html#x`), so a clone works from disk. The
website serves pages without `.html`, so a deploy runs this on its own copy of the tree:

    strip_html_links.py DIRECTORY

Exit 0: no internal `.html` page link is left. Any other exit: do not publish DIRECTORY.

- Changed: relative targets of `<a href>` and of the redirect stubs' meta refresh.
- `index.html` becomes its directory: `../index.html#x` -> `../#x`, `index.html` -> `./`.
- Not changed: external and root-absolute links, canonical / Open Graph URLs, media, 404.html.
- A tree without `.html` links passes through unchanged, as does one stripped before.

SINGLE SOURCE, standard library only: deploys that cannot import the generator carry byte-identical
copies (dist-encrypted, the *-wiki-static Pages workflows). Change this file first, then the copies;
the generator's usr/libexec/mw-static-generator/strip-copies-gate.py stops every deploy while one differs.
"""

import html
import os
import posixpath
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

# The generator quotes attributes with `"`. Quoted values are skipped whole, so a `>` in a title does
# not end the tag. A link this misses is not lost: left_over_links() reads the page with an HTML
# parser and fails the deploy. Excluding `<` keeps the search time linear.
_LINK = re.compile(
    r'(<a\b(?:"[^"]*"|[^"<>])*?\shref="|<meta http-equiv="refresh" content="0; url=)([^"]*)(")',
    re.IGNORECASE)
_NOT_RELATIVE = re.compile(r"[a-z][a-z0-9+.-]*:|/", re.IGNORECASE)
# `&#` starts a character reference (`Don&#x27;t.html`), not a fragment.
_PATH_AND_TAIL = re.compile(r"((?:&#|[^?#])*)(.*)", re.DOTALL)
# Selects the few pages worth a full HTML parse. The dot may be a character reference. The length
# limit keeps the search time linear; a page name has at most 200 characters.
_MAYBE_LEFT = re.compile(
    r"""(?:href|url)\s*=\s*["']?(?![a-z][a-z0-9+.-]*:|//)(?:&#|[^">?#]){0,1000}?(?:\.|&[#\w]+;)html""",
    re.IGNORECASE)
_REFRESH_URL = re.compile(r"\s*[\d.]+\s*[;,]\s*url\s*=\s*(.*)", re.IGNORECASE | re.DOTALL)


def page_files(root: Path) -> set[str]:
    """Every .html file below ROOT, as a path relative to it. A symlink could lead out of ROOT."""
    pages = set()
    for folder, folders, names in os.walk(root):
        for name in folders + [name for name in names if name.endswith(".html")]:
            path = os.path.join(folder, name)
            if os.path.islink(path):
                raise ValueError(f"{path!a} is a symlink")
            if name in names:
                pages.add(os.path.relpath(path, root))
    return pages


def _titles_with_suffix(pages: set[str]) -> set[str]:
    """Pages whose own title ends in `.html` (file `Foo.html.html`, website link `Foo.html`)."""
    titles = {page[:-len(".html")] for page in pages if page.endswith(".html.html")}
    both = sorted(titles & pages)
    if both:
        raise ValueError(f"the website cannot serve both {both[0]!a} and {both[0] + '.html'!a}")
    return titles


def _target(path: str, page: str) -> str:
    """The file or page that the decoded link PATH on PAGE names, relative to the tree root."""
    joined = posixpath.join("/", posixpath.dirname(page), unquote(path))
    return posixpath.normpath(joined).lstrip("/")


def strip_link(value: str, page: str, titles: set[str]) -> str:
    """The website form of the raw attribute VALUE found on PAGE."""
    if _NOT_RELATIVE.match(value):
        return value
    match = _PATH_AND_TAIL.fullmatch(value)
    assert match is not None
    path, tail = match.groups()
    if not path.endswith(".html"):
        return value
    if titles and _target(html.unescape(path), page) in titles:
        return value
    folder, slash, name = path.rpartition("/")
    if name == "index.html":
        return (folder + slash or "./") + tail
    return path[:-len(".html")] + tail


def strip_text(text: str, page: str, titles: set[str]) -> str:
    return _LINK.sub(
        lambda m: m.group(1) + strip_link(m.group(2), page, titles) + m.group(3), text)


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in ("a", "area"):
            self.found.append(values.get("href") or "")
        elif tag == "meta" and (values.get("http-equiv") or "").lower() == "refresh":
            match = _REFRESH_URL.fullmatch(values.get("content") or "")
            if match:
                self.found.append(match.group(1).strip("\"' "))


def left_over_links(text: str, page: str, titles: set[str]) -> list[str]:
    """Internal links of PAGE that still show `.html` on the website."""
    if not _MAYBE_LEFT.search(text):
        return []
    parser = _Links()
    parser.feed(text)
    parser.close()
    left = []
    for link in parser.found:
        path = re.split(r"[?#]", link.strip(), maxsplit=1)[0]
        external = path.startswith("//") or re.match(r"[a-z][a-z0-9+.-]*:", path, re.IGNORECASE)
        if path.endswith(".html") and not external and _target(path, page) not in titles:
            left.append(link)
    return left


def strip_tree(root: Path) -> tuple[int, int]:
    """Strip every page below ROOT except 404.html; return (pages, changed pages)."""
    pages = page_files(root)
    titles = _titles_with_suffix(pages)
    changed = 0
    for page in sorted(pages - {"404.html"}):
        path = root / page
        old = path.read_bytes()
        new = strip_text(old.decode("utf-8"), page, titles).encode("utf-8")
        if new != old:
            # Timestamps stay: nginx derives Last-Modified and ETag from them.
            stat = path.stat()
            path.write_bytes(new)
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            changed += 1
    return len(pages), changed


def check_tree(root: Path) -> list[tuple[str, str]]:
    """(page, link) for every internal `.html` link left below ROOT."""
    pages = page_files(root)
    titles = _titles_with_suffix(pages)
    return [
        (page, link) for page in sorted(pages)
        for link in left_over_links((root / page).read_bytes().decode("utf-8"), page, titles)]


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: strip_html_links.py DIRECTORY", file=sys.stderr)
        return 2
    root = Path(argv[0])
    pages, changed = strip_tree(root)
    if not pages:
        print(f"strip_html_links: ERROR: no .html file below {argv[0]!a}", file=sys.stderr)
        return 1
    left = check_tree(root)
    for page, link in left[:20]:
        print(f"strip_html_links: ERROR: .html link left on {page!a}: {link!a}", file=sys.stderr)
    if left:
        print(f"strip_html_links: ERROR: {len(left)} .html link(s) left", file=sys.stderr)
        return 1
    print(f"strip_html_links: {changed} of {pages} pages changed, no .html link left")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
