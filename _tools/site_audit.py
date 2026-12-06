"""Crawl a published copy of the site and report what is mechanically broken.

This is the acceptance test for the published output. It serves a folder the way
serve_publish.py does (same MIME types, same fallback to index.html) on a free
port, opens every route twice in headless Chromium, and writes what it found.

Routes: every address in the folder's sitemap.xml, plus /404.html.

Each route is opened twice:

  1. Booted, JavaScript on. The crawl waits for the page and for the Blazor app
     to finish booting (15 seconds at most), lets the page settle, clicks every
     diagram toggle and waits for the diagram, then reads links, images, diagram
     containers, console errors, page errors, requests that answered 400 or more,
     and sideways scrolling at 360, 768 and 1280 pixels wide.
  2. Saved HTML, JavaScript off. The same route again, to read what a visitor
     without scripts, or a crawler, receives: the page's main text, every image,
     and a text or svg fallback for every diagram of the booted page.

Service workers are blocked so that every request reaches the server and the
result depends on the folder alone.

Three rules are stricter than they look, on purpose:

  * A same-site link must be a real file in the folder, with the same casing.
    serve_publish.py answers 200 from index.html for any unknown path without
    a dot. GitHub Pages, where the site lives, answers 404 there, and its disk
    is case-sensitive.
  * "Main text" is the visible text of the booted page's main element, compared
    with the saved HTML in six-word phrases (letters and digits only, so
    punctuation and inline markup do not matter). It is a problem when less than
    TEXT_COVERAGE_MIN of the phrases is found and the lines missing altogether
    add up to more than TEXT_MISSING_MIN characters.
  * An off-site link is requested once, with a 15 second limit. Only 404 and 410
    are problems. Any other answer, a timeout or a certificate error is listed
    under "unchecked" with the status, never as a problem.

With --no-offsite no off-site address is requested at all. Each is listed under
"unchecked" as not requested, one line per address. The refusal sits in two
places: the links are never handed to the request, and the one function that
requests an address refuses it again. The pages themselves still load what they
embed, the Google Fonts stylesheet among it.

Statistics scripts are held back. The published pages carry the Cloudflare
beacon when the Pages workflow sets its token, and from a test address that
server refuses the send: Chromium prints the refusal as a console error on every
route, which says nothing about the site. The audit refuses the beacon's
requests before they leave the machine, ignores what the page prints about
them, and lists the refusal once under "unchecked", so it is never mistaken for
a clean run. HELD_BACK_HOSTS names the hosts.

Problems, by kind: link, image, diagram, overflow and prerender as described
above; console for an error the page printed, pageerror for an uncaught
exception, request for anything that answered 400 or more, failed on this site,
or reached the request under --no-offsite (a mistake in this script, never in
the site); boot for an app that did not finish booting in 15 seconds, page for a
route that could not be opened or read. "source" is the one file that holds the
link or image address, when exactly one does; otherwise _tools/prerender.py for
anything in the saved HTML; otherwise empty.

Standard output holds one PROBLEM line per problem, one UNCHECKED line per
thing that could not be checked, then the SUMMARY line. Progress goes to
standard error.

The result has exactly three keys: routes (the routes opened), defects (kind,
route, target, observed, source) and unchecked (strings).

Exit codes: 0 clean, 3 problems found, 2 the crawler itself failed.

Usage:  python _tools/site_audit.py [folder] [--json result.json] [--no-offsite]
        folder defaults to publish/wwwroot
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FOLDER = REPO_ROOT / "publish" / "wwwroot"

EXIT_CLEAN = 0
EXIT_CRAWLER_FAILED = 2
EXIT_PROBLEMS = 3

PAGE_LOAD_LIMIT_MS = 30_000
BOOT_LIMIT_MS = 15_000        # the limit for the Blazor app to finish booting
SETTLE_LIMIT_MS = 10_000      # network idle after boot; running out of it is noted, not a problem
SETTLE_DELAY_MS = 400
DIAGRAM_LIMIT_MS = 30_000
IMAGE_LIMIT_MS = 10_000
OFFSITE_LIMIT_MS = 15_000     # the limit for each off-site link
AUDIT_BUDGET_S = 9 * 60       # nothing new starts after this; the whole audit has 10 minutes
VIEWPORT = {"width": 1280, "height": 800}
VIEWPORT_WIDTHS = (360, 768, 1280)
OVERFLOW_WIDTHS = VIEWPORT_WIDTHS + (720, 730)

SHINGLE_WORDS = 6             # words per phrase in the main-text comparison
TEXT_COVERAGE_MIN = 0.85      # below this share of phrases found, the saved HTML lacks the main text
TEXT_MISSING_MIN = 200        # ... and the lines missing altogether must add up to more than this
FALLBACK_MIN_CHARS = 40       # text this long counts as a diagram's text fallback

BOOTED = "booted"
STATIC = "static"
CHROME = ("header", "footer", "dock")
LAYOUT_FILE = "src/Cv.Web/Layout/MainLayout.razor"
PRERENDER_FILE = "_tools/prerender.py"
SHELL_FILE = "src/Cv.Web/wwwroot/index.html"
DIAGRAM_JS_FILE = "src/Cv.Web/wwwroot/js/diagram-interop.js"
CV_DATA_FILE = "src/Cv.Web/wwwroot/data/cv.json"

# Statistics scripts the audit holds back (see the module docstring). The pattern
# matches an address on one of these hosts, or on a subdomain of one.
HELD_BACK_HOSTS = ("cloudflareinsights.com",)
HELD_BACK_URL = re.compile(
    r"^https?://(?:[a-z0-9-]+\.)*(?:" + "|".join(re.escape(host) for host in HELD_BACK_HOSTS) + r")(?:[/:?#]|$)",
    re.IGNORECASE,
)

# The published-site server, reused as it is. No bytecode is written into _tools.
sys.dont_write_bytecode = True
from serve_publish import BlazorHandler  # noqa: E402  (same folder as this script)

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_MISSING = ""
except ImportError as import_error:  # reported by main(); nothing below runs without it
    PlaywrightError = PlaywrightTimeoutError = Exception
    sync_playwright = None
    PLAYWRIGHT_MISSING = str(import_error)


# --------------------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------------------


def squash(text: str) -> str:
    """Whitespace collapsed, so two renderings of one text compare equal."""
    return " ".join(text.split())


def letters_and_digits(text: str) -> str:
    """Lowercased letters and digits with single spaces: punctuation and markup drop out."""
    return " ".join("".join(c if c.isalnum() or c.isspace() else " " for c in text.casefold()).split())


def phrases(line: str, width: int = SHINGLE_WORDS) -> list[str]:
    """Every run of `width` words in the line; a short line is one phrase."""
    words = letters_and_digits(line).split()
    if not words:
        return []
    if len(words) <= width:
        return [" ".join(words)]
    return [" ".join(words[i:i + width]) for i in range(len(words) - width + 1)]


def text_coverage(lines: list[str], haystack: str) -> tuple[int, int, list[str]]:
    """(phrases found, phrases total, lines of three or more words with no phrase found)."""
    found = total = 0
    missing = []
    for line in lines:
        group = phrases(line)
        if not group:
            continue
        hits = sum(1 for phrase in group if phrase in haystack)
        total += len(group)
        found += hits
        if hits == 0 and len(letters_and_digits(line).split()) >= 3:
            missing.append(line)
    return found, total, missing


def one_line(text: str, limit: int = 400) -> str:
    """A text safe to print on one line."""
    return squash(text)[:limit]


# --------------------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------------------


def route_key(path: str) -> str:
    """A path without query, trailing slash or percent-encoding: '/cv/' and '/cv' are one page."""
    path = unquote(path.split("?", 1)[0]) or "/"
    return path if path == "/" else (path.rstrip("/") or "/")


def file_for(root: Path, url_path: str) -> str:
    """'' when the path is a real file or a folder holding index.html, spelled exactly so.

    Otherwise, why not. The disk on Windows ignores case and serve_publish.py answers
    unknown paths from index.html; GitHub Pages does neither.
    """
    shown = route_key(url_path) or url_path
    current = root
    for part in [piece for piece in unquote(url_path.split("?", 1)[0]).split("/") if piece]:
        try:
            names = os.listdir(current)
        except OSError:
            return f"there is no file '{shown}' in the folder"
        if part not in names:
            if part.lower() in {name.lower() for name in names}:
                return f"'{shown}' is spelled differently from the file on disk, whose name the host keeps case-sensitive"
            return f"there is no file '{shown}' in the folder"
        current = current / part
    if current.is_file():
        return ""
    if current.is_dir() and (current / "index.html").is_file():
        return ""
    return f"there is no file '{shown}' in the folder"


class Sources:
    """The repository's own files, to find the one that literally contains a link or image target."""

    def __init__(self, repo_root: Path):
        self.data: dict[str, str] = {}
        self.app: dict[str, str] = {}
        self.shell: dict[str, str] = {}
        web = repo_root / "src" / "Cv.Web"
        for path in sorted(web.rglob("*")):
            parts = path.relative_to(repo_root).parts
            if not path.is_file() or {"bin", "obj", "lib"} & set(parts):
                continue
            if path.suffix.lower() not in (".razor", ".cs", ".js", ".html", ".css", ".json"):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            name = path.relative_to(repo_root).as_posix()
            if "/data/" in name:
                self.data[name] = text
            else:
                self.app[name] = text
        for name in (PRERENDER_FILE, SHELL_FILE):
            path = repo_root / name
            if path.is_file():
                self.shell[name] = path.read_text(encoding="utf-8", errors="replace")

    @staticmethod
    def unique(target: str, texts: dict[str, str]) -> str:
        """The one file containing the target, or '' when there is none or more than one."""
        if len(target) < 6:
            return ""
        hits = [name for name, text in texts.items() if target in text]
        return hits[0] if len(hits) == 1 else ""


# --------------------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------------------


class SiteServer(ThreadingHTTPServer):
    """serve_publish.py's handler on a free port, quiet about clients that hang up."""

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return  # a page was closed mid-request; the browser side records any real failure
        print(f"site_audit: server error while serving {client_address}: {error!r}", file=sys.stderr)


def start_server(root: Path) -> SiteServer:
    server = SiteServer(("localhost", 0), partial(BlazorHandler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True, name="site-audit-server").start()
    return server


# --------------------------------------------------------------------------------------
# What the pages are asked. Each string is a function handed to page.evaluate().
# --------------------------------------------------------------------------------------

# js/boot.js moves the static page into #app-static, boots into a hidden #app and
# swaps them in one step. Booted means the swap happened and the app's own page is
# showing: an h1 exists and no loading placeholder is left.
BOOTED_JS = r"""() => {
  const app = document.getElementById('app');
  if (!app || app.hidden) { return false; }
  if (document.getElementById('app-static')) { return false; }
  if (app.querySelector('.booting, .loading, .prerendered')) { return false; }
  return Boolean(app.querySelector('h1'));
}"""

BOOT_STATE_JS = r"""() => [
  document.getElementById('app-static') ? 'the static page is still showing' : 'the static page was not kept',
  (document.getElementById('app') || {}).hidden ? 'the app element is hidden' : 'the app element is showing',
  typeof Blazor === 'undefined' ? 'the Blazor script is not loaded' : 'the Blazor script is loaded',
  (() => {
    const panel = document.getElementById('blazor-error-ui');
    return panel && getComputedStyle(panel).display !== 'none' ? 'the error panel reads: ' + panel.textContent.trim().slice(0, 80) : 'no error panel';
  })(),
].join(', ')"""

PAGE_HELPERS_JS = r"""
const where = (el) => {
  const nav = el.closest('nav');
  if (nav && ((nav.getAttribute('aria-label') || '').toLowerCase().includes('contact') || el.closest('[class*="contact-dock"]'))) { return 'dock'; }
  if (el.closest('footer')) { return 'footer'; }
  if (el.closest('header')) { return 'header'; }
  if (el.closest('main')) { return 'main'; }
  return 'elsewhere';
};
const describe = (el) => {
  const cls = typeof el.className === 'string' ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 3).join('.') : '';
  return el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (cls ? '.' + cls : '');
};
"""

COLLECT_JS = "() => {" + PAGE_HELPERS_JS + r"""
  const links = [...document.querySelectorAll('a[href], area[href]')].map((a) => ({
    href: a.getAttribute('href'), url: a.href, text: (a.textContent || '').trim().slice(0, 60), where: where(a),
  }));
  const images = [...document.images].map((img) => ({
    src: img.getAttribute('src') || '', url: img.currentSrc || img.src, alt: img.hasAttribute('alt'),
    loaded: img.complete && img.naturalWidth > 0, complete: img.complete, naturalWidth: img.naturalWidth, where: where(img),
  }));
  const title = document.querySelector('main h1') || document.querySelector('#app h1') || document.querySelector('h1');
  return {
    links, images, ids: [...document.querySelectorAll('[id]')].map((el) => el.id),
    title: title ? title.textContent : '',
  };
}"""

IDS_JS = "() => [...document.querySelectorAll('[id]')].map((el) => el.id)"

IMAGES_EAGER_JS = "() => { for (const img of document.images) { img.loading = 'eager'; } }"
IMAGES_SETTLED_JS = "() => [...document.images].every((img) => img.complete)"

DIAGRAM_HELPERS_JS = r"""
const BOX = '[class*="diagram" i], [class*="mermaid" i], [id*="diagram" i], [id*="mermaid" i], [data-diagram], [data-mermaid]';
const FALLBACK = '.diagram__fallback, [class*="diagram__fallback"], [data-diagram-fallback]';
const NOT_A_BOX = new Set(['BUTTON', 'SUMMARY', 'A', 'LABEL', 'INPUT', 'SELECT', 'TEXTAREA', 'OPTION', 'TEMPLATE']);
// A diagram container is an HTML element whose class, id or data attribute names it
// a diagram or a Mermaid source. Left out by class: whatever the caller names.
const boxes = (leftOut) => [...document.querySelectorAll(BOX)].filter((el) =>
  el.namespaceURI === 'http://www.w3.org/1999/xhtml'
  && !NOT_A_BOX.has(el.tagName)
  && ![...el.classList].some((name) => leftOut.test(name)));
// A wrapper counts only when nothing inside it is drawn into: the innermost box is the one.
const innermost = (list) => list.filter((el) => !list.some((other) => other !== el && el.contains(other)));
const svgState = (box) => {
  const svg = box.querySelector('svg');
  if (!svg) { return { present: false, shapes: 0, text: '', error: false, width: 0, height: 0 }; }
  const shapes = svg.querySelectorAll('path, rect, circle, ellipse, polygon, polyline, line, text, image, foreignObject, use').length;
  const copy = svg.cloneNode(true);
  copy.querySelectorAll('style').forEach((el) => el.remove());
  const text = (copy.textContent || '').replace(/\s+/g, ' ').trim();
  const errorMarks = [...svg.querySelectorAll('[class]')].filter((el) =>
    [...el.classList].some((name) => name === 'error' || name.startsWith('error-'))).length;
  const rect = svg.getBoundingClientRect();
  return {
    present: true, shapes, text: text.slice(0, 160),
    error: errorMarks > 0 || /syntax error|error found/i.test(text),
    width: Math.round(rect.width), height: Math.round(rect.height),
  };
};
const drawn = () => innermost(boxes(/toggle|fallback|label|title|caption|icon|btn|button/i)).filter((box) => svgState(box).present).length;
"""

# In the booted page the toggle that opens a diagram and the fallback shown when
# drawing fails are not containers. In the saved HTML the fallback is the point.
BOXES_BOOTED_JS = "toggle|fallback|label|title|caption|icon|btn|button"
BOXES_STATIC_JS = "toggle|label|title|caption|icon|btn|button"

MARK_TOGGLES_JS = "() => {" + PAGE_HELPERS_JS + r"""
  const toggles = [...document.querySelectorAll('button, summary, [role="button"]')].filter((el) =>
    el.matches('.diagram__toggle, [data-diagram-toggle], [data-mermaid-toggle]')
    || /diagram|mermaid/i.test((el.textContent || '').trim()));
  toggles.forEach((el, index) => {
    el.setAttribute('data-audit-toggle', String(index));
    el.setAttribute('data-audit-toggle-label', (el.textContent || '').trim());
  });
  return toggles.length;
}"""

TOGGLE_LABEL_JS = "(index) => (document.querySelector('[data-audit-toggle=\"' + index + '\"]') || {getAttribute: () => ''}).getAttribute('data-audit-toggle-label')"

COUNT_DRAWN_JS = "() => {" + DIAGRAM_HELPERS_JS + " return drawn(); }"
COUNT_FALLBACKS_JS = "() => {" + DIAGRAM_HELPERS_JS + " return document.querySelectorAll(FALLBACK).length; }"

DIAGRAM_SETTLED_JS = "(baseline) => {" + DIAGRAM_HELPERS_JS + " return drawn() > baseline[0] || document.querySelectorAll(FALLBACK).length > baseline[1]; }"

READ_DIAGRAMS_JS = "() => {" + PAGE_HELPERS_JS + DIAGRAM_HELPERS_JS + "const leftOut = /" + BOXES_BOOTED_JS + "/i;" + r"""
  const headings = [...document.querySelectorAll('h1, h2, h3, h4')];
  const lastHeadingBefore = (el) => {
    let found = '';
    for (const heading of headings) {
      if (heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) { found = (heading.textContent || '').trim(); }
    }
    return found;
  };
  return {
    boxes: innermost(boxes(leftOut)).map((box, index) => ({ desc: describe(box) + ' [' + (index + 1) + ']', svg: svgState(box) })),
    toggles: [...document.querySelectorAll('[data-audit-toggle]')].map((el, index) => {
      let next = el.nextElementSibling;
      while (next && next.tagName !== 'PRE') { next = next.nextElementSibling; }
      return {
        desc: describe(el) + ' [' + (index + 1) + ']', label: el.getAttribute('data-audit-toggle-label') || (el.textContent || '').trim(),
        source: (next ? next.textContent : '').trim(), heading: lastHeadingBefore(el),
      };
    }),
    fallbacks: [...document.querySelectorAll(FALLBACK)].map((el) => describe(el) + ': ' + (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80)),
  };
}"""

READ_STATIC_BOXES_JS = "() => {" + PAGE_HELPERS_JS + DIAGRAM_HELPERS_JS + "const leftOut = /" + BOXES_STATIC_JS + "/i;" + r"""
  return innermost(boxes(leftOut)).map((box, index) => {
    const copy = box.cloneNode(true);
    copy.querySelectorAll('button, summary, script, style').forEach((el) => el.remove());
    return { desc: describe(box) + ' [' + (index + 1) + ']', svg: Boolean(box.querySelector('svg')), chars: (copy.textContent || '').trim().length };
  });
}"""

OVERFLOW_JS = "() => {" + PAGE_HELPERS_JS + r"""
  const limit = window.innerWidth + 1;
  const clipped = (el) => {
    for (let node = el.parentElement; node && node !== document.documentElement; node = node.parentElement) {
      const overflow = getComputedStyle(node).overflowX;
      if (overflow === 'auto' || overflow === 'scroll' || overflow === 'hidden' || overflow === 'clip') { return true; }
    }
    return false;
  };
  const offenders = [...document.querySelectorAll('body *')].filter((el) => {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.right <= limit) { return false; }
    if (getComputedStyle(el).position === 'fixed') { return false; }
    return !clipped(el);
  });
  const outermostOffenders = offenders.filter((el) => !offenders.some((other) => other !== el && other.contains(el)));
  return {
    scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth,
    culprits: outermostOffenders
      .sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right).slice(0, 4)
      .map((el) => describe(el) + ' ends at ' + Math.round(el.getBoundingClientRect().right) + 'px'),
  };
}"""

# The booted page's main text as a reader sees it: no buttons, icons, screen-reader-only text.
HIDE_CSS = ".visually-hidden, [aria-hidden='true'], button, svg, script, style, noscript, template { display: none !important; }"
LINES_JS = r"""() => {
  const main = document.querySelector('main') || document.getElementById('app');
  return main ? main.innerText.split(/\r?\n/).map((line) => line.trim()).filter((line) => line.length > 0) : [];
}"""

# Everything the saved HTML holds, whichever CSS hides it.
SAVED_TEXT_JS = r"""() => {
  const copy = document.body.cloneNode(true);
  copy.querySelectorAll('script, style, noscript, template').forEach((el) => el.remove());
  return copy.textContent;
}"""

VISIBILITY_JS = "() => {" + PAGE_HELPERS_JS + r"""
  const hiddenBy = (el) => {
    for (let node = el; node && node !== document.documentElement; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (style.display === 'none') { return describe(node) + ' has display: none'; }
      if (style.visibility === 'hidden') { return describe(node) + ' has visibility: hidden'; }
      if (style.opacity === '0') { return describe(node) + ' has opacity: 0'; }
    }
    return '';
  };
  const block = document.querySelector('.prerendered');
  const main = document.querySelector('main') || document.getElementById('app');
  return {
    block: Boolean(block), hiddenBy: block ? hiddenBy(block) : '', blockHeight: block ? Math.round(block.getBoundingClientRect().height) : 0,
    visibleChars: main ? (main.innerText || '').trim().length : 0, totalChars: main ? (main.textContent || '').trim().length : 0,
  };
}"""


# --------------------------------------------------------------------------------------
# The crawl
# --------------------------------------------------------------------------------------


class CrawlerError(Exception):
    """The crawl itself could not go on: the browser was lost, a page could not be opened."""


@dataclass
class Defect:
    kind: str
    route: str
    target: str
    observed: str
    states: set[str] = field(default_factory=set)
    where: str = ""
    needle: str = ""         # the link or image address as written, to look for its source


class Auditor:
    def __init__(self, root: Path, started: float, no_offsite: bool = False):
        self.root = root
        self.started = started
        self.no_offsite = no_offsite       # never request an address off this site
        self.base = ""                  # http://localhost:<port>
        self.local_host = ""            # localhost:<port>
        self.site_host = ""             # the public host the sitemap names
        self.server: SiteServer | None = None
        self.browser = None
        self.booted_context = None
        self.static_context = None
        self.sources = Sources(REPO_ROOT)

        self.routes: list[str] = []
        self.opened: list[str] = []
        self.defects: list[Defect] = []
        self.defect_index: dict[tuple, Defect] = {}
        self.unchecked: dict[str, set[str]] = {}        # message -> routes it was seen on
        self.link_refs: list[dict] = []
        self.booted_ids: dict[str, set[str] | None] = {}
        self.static_ids: dict[str, set[str] | None] = {}
        self.events: dict[tuple[str, str], dict] = {}
        self.status_cache: dict[str, tuple[int, str] | str] = {}
        self.cut_short: list[str] = []

    # -- bookkeeping -------------------------------------------------------------------

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def add(self, kind: str, route: str, target: str, observed: str, state: str = "",
            where: str = "", needle: str = "") -> None:
        """Record a problem once, however often and in whichever state it was seen."""
        key = (kind, route, target, observed)
        defect = self.defect_index.get(key)
        if defect is None:
            defect = Defect(kind, route, squash(target)[:200], squash(observed)[:400])
            self.defect_index[key] = defect
            self.defects.append(defect)
        if state:
            defect.states.add(state)
        defect.where = defect.where or where
        defect.needle = defect.needle or needle

    def note_unchecked(self, message: str, route: str) -> None:
        self.unchecked.setdefault(message, set()).add(route)

    def is_local(self, url: str) -> bool:
        return urlparse(url).netloc == self.local_host

    def is_own_host(self, netloc: str) -> bool:
        """True for the local server's host or the public host the sitemap names."""
        return netloc in (self.local_host, self.site_host)

    def shown(self, url: str) -> str:
        """A local URL as its path and query; any other URL as it is."""
        return url[len(self.base):] if url.startswith(self.base + "/") else url

    # -- server and browser ------------------------------------------------------------

    def serve(self) -> None:
        self.server = start_server(self.root)
        self.local_host = f"localhost:{self.server.server_address[1]}"
        self.base = f"http://{self.local_host}"

    def hold_back(self, intercepted) -> None:
        """Refuse a statistics script's request, and note it so the refusal is never mistaken for a clean run."""
        request = intercepted.request
        try:
            page = request.frame.url
        except PlaywrightError:
            page = ""  # a request that came from no frame
        self.note_unchecked(
            f"the statistics script on {urlparse(request.url).netloc} was held back and not checked: "
            "from a test address its server refuses the send, which is no fault of the site",
            self.shown(page) if page.startswith("http") else "",
        )
        try:
            intercepted.abort("blockedbyclient")
        except PlaywrightError:
            pass  # the page is already gone; what was held back is noted

    def open_page(self, context, route: str, state: str):
        """A new page whose console, errors, responses and failed requests are kept for the route."""
        events = {"console": [], "pageerror": [], "answered": [], "failed": [], "warnings": []}
        self.events[(route, state)] = events
        page = context.new_page()

        def on_console(msg) -> None:
            try:
                text = msg.text
                location = msg.location or {}
                if HELD_BACK_URL.match(location.get("url", "")) or any(host in text.lower() for host in HELD_BACK_HOSTS):
                    return  # a held-back statistics script; the refusal is noted once for the whole audit
                if msg.type == "warning" and text.startswith("Diagram rendering unavailable"):
                    events["warnings"].append(text)  # why a diagram fell back to its source
                    return
                if msg.type != "error":
                    return
                if text.startswith("Failed to load resource"):
                    return  # the response itself is reported as a request problem
                if text.startswith("Uncaught"):
                    return  # the same exception arrives as a page error
                events["console"].append((text, f"{location.get('url', '')}:{location.get('lineNumber', 0)}"))
            except Exception as error:  # the crawler's own listener must not take the crawl down silently
                self.note_unchecked(f"a console message could not be read ({error!r})", route)

        def on_response(response) -> None:
            if response.status >= 400 and not HELD_BACK_URL.match(response.url):
                events["answered"].append((response.status, response.url))

        def on_request_failed(request) -> None:
            if HELD_BACK_URL.match(request.url):
                return  # held back on purpose; that is noted once for the whole audit
            failure = request.failure or ""
            if "ERR_ABORTED" in failure:
                return  # the page cancelled the request itself; that is not an answer
            if context is self.static_context and request.resource_type == "script":
                return  # with JavaScript off, Chromium blocks the loader's script import and calls it 'csp'; scripts are the booted pass's business
            events["failed"].append((request.url, failure))

        page.on("console", on_console)
        page.on("pageerror", lambda error: events["pageerror"].append(str(error)))
        page.on("response", on_response)
        page.on("requestfailed", on_request_failed)
        return page

    @staticmethod
    def close(page) -> None:
        try:
            page.close()
        except PlaywrightError:
            pass  # already gone; whatever happened before is recorded

    # -- one route ---------------------------------------------------------------------

    def crawl(self, route: str) -> None:
        gap = file_for(self.root, route)
        if gap:
            self.add("link", route, route, f"this address is listed as a route, but {gap}: the host would answer 404")
        self.booted_ids[route_key(route)] = None
        self.static_ids[route_key(route)] = None
        clock = time.monotonic()
        booted = self.crawl_booted(route)
        boot_seconds = time.monotonic() - clock
        static = self.crawl_static(route)
        if booted is not None and static is not None:
            self.compare(route, booted, static)
        print(f"route {route}: booted page {boot_seconds:.1f}s, saved HTML {time.monotonic() - clock - boot_seconds:.1f}s",
              file=sys.stderr, flush=True)

    def wait_for_boot(self, page, route: str) -> bool:
        try:
            page.wait_for_function(BOOTED_JS, timeout=BOOT_LIMIT_MS)
            return True
        except PlaywrightTimeoutError:
            state = page.evaluate(BOOT_STATE_JS)
            self.add("boot", route, "Blazor app",
                     f"it did not finish booting within {BOOT_LIMIT_MS // 1000} s: {state}", BOOTED)
            return False

    def settle(self, page, route: str) -> None:
        """Let the app finish what it renders after the handover, then read the page."""
        try:
            page.wait_for_load_state("networkidle", timeout=SETTLE_LIMIT_MS)
        except PlaywrightTimeoutError:
            self.note_unchecked(f"the network never went idle within {SETTLE_LIMIT_MS // 1000}s after boot; later requests are not seen", route)
        page.wait_for_timeout(SETTLE_DELAY_MS)

    def wait_for_images(self, page) -> None:
        """Ask for every image now, lazy ones too, then wait for them to finish."""
        page.evaluate(IMAGES_EAGER_JS)
        try:
            page.wait_for_function(IMAGES_SETTLED_JS, timeout=IMAGE_LIMIT_MS)
        except PlaywrightTimeoutError:
            pass  # an image that never finishes is reported by the image check

    def read_links_and_images(self, route: str, state: str, collected: dict) -> None:
        for link in collected["links"]:
            self.link_refs.append({"route": route, "state": state, "href": link["href"], "url": link["url"], "text": link["text"], "where": link["where"]})
        for image in collected["images"]:
            shown = image["src"] or image["url"]
            if not image["alt"]:
                self.add("image", route, shown, "the image has no alt attribute", state, image["where"], image["src"])
            if not image["loaded"]:
                still = "" if image["complete"] else f", still loading after {IMAGE_LIMIT_MS // 1000} s"
                self.add("image", route, shown, f"the image did not load (naturalWidth {image['naturalWidth']}{still})", state, image["where"], image["src"])

    def crawl_booted(self, route: str) -> dict | None:
        page = self.open_page(self.booted_context, route, BOOTED)
        result: dict | None = None
        try:
            page.goto(self.base + route, wait_until="load", timeout=PAGE_LOAD_LIMIT_MS)
            result = {"booted": self.wait_for_boot(page, route)}
            self.settle(page, route)
            self.wait_for_images(page)
            result.update(page.evaluate(COLLECT_JS))
            self.read_links_and_images(route, BOOTED, result)
            self.booted_ids[route_key(route)] = set(result["ids"])

            if result["booted"]:
                diagrams = self.open_diagrams(page, route)
            else:
                diagrams = page.evaluate(READ_DIAGRAMS_JS)
            result["diagrams"] = diagrams
            self.report_diagrams(route, diagrams)

            self.measure_overflow(page, route, BOOTED)
            page.add_style_tag(content=HIDE_CSS)
            result["lines"] = page.evaluate(LINES_JS)
        except PlaywrightError as error:
            self.add("page", route, route, f"the booted page could not be audited: {one_line(str(error), 300)}", BOOTED)
            result = None
        finally:
            self.close(page)
        self.report_events(route, BOOTED)
        return result

    def crawl_static(self, route: str) -> dict | None:
        page = self.open_page(self.static_context, route, STATIC)
        result: dict | None = None
        try:
            page.goto(self.base + route, wait_until="load", timeout=PAGE_LOAD_LIMIT_MS)
            self.wait_for_images(page)
            result = {"saved": squash(page.evaluate(SAVED_TEXT_JS))}
            result.update(page.evaluate(COLLECT_JS))
            self.static_ids[route_key(route)] = set(result["ids"])
            self.read_links_and_images(route, STATIC, result)
            self.measure_overflow(page, route, STATIC)
            result["visibility"] = page.evaluate(VISIBILITY_JS)
            result["boxes"] = page.evaluate(READ_STATIC_BOXES_JS)
        except PlaywrightError as error:
            self.add("page", route, route, f"the saved HTML could not be audited: {one_line(str(error), 300)}", STATIC)
            result = None
        finally:
            self.close(page)
        self.report_events(route, STATIC)
        return result

    # -- diagrams ----------------------------------------------------------------------

    def open_diagrams(self, page, route: str) -> dict:
        """Click every diagram toggle, one at a time, and wait for what each one draws."""
        for index in range(page.evaluate(MARK_TOGGLES_JS)):
            name = f"diagram toggle '{page.evaluate(TOGGLE_LABEL_JS, index) or index + 1}'"
            drawn = page.evaluate(COUNT_DRAWN_JS)
            fallbacks = page.evaluate(COUNT_FALLBACKS_JS)
            try:
                page.locator(f'[data-audit-toggle="{index}"]').first.click(timeout=5_000)
            except PlaywrightTimeoutError as error:
                self.add("diagram", route, name, "the toggle could not be clicked: " + one_line(str(error), 200), BOOTED)
                continue
            try:
                page.wait_for_function(DIAGRAM_SETTLED_JS, arg=[drawn, fallbacks], timeout=DIAGRAM_LIMIT_MS)
            except PlaywrightTimeoutError:
                self.add("diagram", route, name, f"clicking it drew no diagram within {DIAGRAM_LIMIT_MS // 1000} s", BOOTED)
        return page.evaluate(READ_DIAGRAMS_JS)

    def report_diagrams(self, route: str, diagrams: dict) -> None:
        for box in diagrams["boxes"]:
            svg = box["svg"]
            if not svg["present"]:
                self.add("diagram", route, box["desc"], "the diagram container holds no svg", BOOTED)
            elif svg["shapes"] == 0:
                self.add("diagram", route, box["desc"], "its svg is empty: nothing is drawn in it", BOOTED)
            elif svg["width"] == 0 or svg["height"] == 0:
                self.add("diagram", route, box["desc"], f"its svg is not shown: {svg['width']} by {svg['height']} pixels", BOOTED)
            elif svg["error"]:
                self.add("diagram", route, box["desc"], "its svg holds error text: " + one_line(svg["text"], 120), BOOTED)
        for fallback in diagrams["fallbacks"]:
            why = self.events.get((route, BOOTED), {}).get("warnings", [])
            reason = f"; the console says: {one_line(why[0], 160)}" if why else ""
            self.add("diagram", route, "diagram fallback",
                     f"the renderer was unavailable and the source was shown instead ({fallback}){reason}", BOOTED)

    # -- sideways scrolling --------------------------------------------------------------

    def measure_overflow(self, page, route: str, state: str) -> None:
        for width in OVERFLOW_WIDTHS:
            page.set_viewport_size({"width": width, "height": VIEWPORT["height"]})
            page.wait_for_timeout(200)  # give layout a moment to follow the new width
            measured = page.evaluate(OVERFLOW_JS)
            if measured["scrollWidth"] > measured["innerWidth"] + 1:
                past = "; ".join(measured["culprits"]) or "no element could be named"
                self.add("overflow", route, f"{width}px wide, {state}",
                         f"the page scrolls sideways: the content is {measured['scrollWidth']}px wide in a {measured['innerWidth']}px window. Past the edge: {past}",
                         state)

    # -- what the browser reported --------------------------------------------------------

    def report_events(self, route: str, state: str) -> None:
        events = self.events.pop((route, state), None)
        if not events:
            return
        for text, place in events["console"]:
            target = self.shown(place).lstrip("/") if place.startswith("http") else "console"
            self.add("console", route, target, one_line(text, 300), state)
        for text in events["pageerror"]:
            first, _, rest = text.partition("\n")
            at = next((line.strip()[3:] for line in rest.splitlines() if line.strip().startswith("at ")), "")
            self.add("pageerror", route, self.shown(at) or "an uncaught exception", one_line(first, 300), state)
        for status, url in events["answered"]:
            self.add("request", route, self.shown(url), f"answered HTTP {status}", state)
        for url, failure in events["failed"]:
            if self.is_local(url):
                self.add("request", route, self.shown(url), f"the request failed: {failure}", state)
            else:
                self.note_unchecked(f"the resource {url} could not be loaded ({failure})", route)

    # -- saved HTML against the booted page -----------------------------------------------

    def compare(self, route: str, booted: dict, static: dict) -> None:
        if not booted["booted"]:
            return  # the booted page never came; there is nothing to compare the saved HTML with
        saved = static["saved"]
        haystack = letters_and_digits(saved)

        title = squash(booted["title"])
        if title and letters_and_digits(title) not in haystack:
            own = squash(static["title"]) or "no h1"
            self.add("prerender", route, "h1", f"the page's title '{one_line(title, 120)}' is not in the saved HTML, whose h1 reads '{one_line(own, 120)}'", STATIC)

        found, total, missing = text_coverage(booted.get("lines", []), haystack)
        missing_chars = sum(len(line) for line in missing)
        if total and found / total < TEXT_COVERAGE_MIN and missing_chars > TEXT_MISSING_MIN:
            examples = "; ".join(one_line(line, 90) for line in sorted(missing, key=len, reverse=True)[:3])
            self.add("prerender", route, "main text",
                     f"the saved HTML holds {found / total:.0%} of the booted page's main text ({total} phrases of {SHINGLE_WORDS} words); "
                     f"{len(missing)} lines, {missing_chars} characters, are missing altogether, e.g. {examples}", STATIC)

        saved_images = {image["url"] for image in static["images"]}
        for image in booted["images"]:
            if image["url"] not in saved_images:
                self.add("prerender", route, image["src"] or image["url"], "this image is in the booted page but not in the saved HTML", STATIC)

        for box in static["boxes"]:
            if not box["svg"] and box["chars"] < FALLBACK_MIN_CHARS:
                self.add("prerender", route, box["desc"],
                         f"the diagram container in the saved HTML holds neither an svg nor text ({box['chars']} characters)", STATIC)

        drawn_boxes = [box for box in static["boxes"] if box["svg"] or box["chars"] >= FALLBACK_MIN_CHARS]
        for index, toggle in enumerate(booted["diagrams"]["toggles"]):
            source = squash(toggle["source"])
            has_text = len(source) >= 20 and source in saved
            has_box = index < len(drawn_boxes)
            if not has_text and not has_box:
                where = f" under '{toggle['heading']}'" if toggle["heading"] else ""
                self.add("prerender", route, f"diagram{where}",
                         "the saved HTML has no text or svg fallback for this diagram; it is opened by the toggle "
                         f"'{toggle['label']}'" + where, STATIC)

        shown = static["visibility"]
        if shown["hiddenBy"]:
            self.add("prerender", route, "main text", f"without JavaScript the main text is hidden: {shown['hiddenBy']}", STATIC)
        elif shown["block"] and shown["blockHeight"] == 0:
            self.add("prerender", route, "main text", "without JavaScript the prerendered block has no height", STATIC)
        if shown["totalChars"] >= 200 and shown["visibleChars"] * 2 < shown["totalChars"]:
            self.add("prerender", route, "main text",
                     f"without JavaScript only {shown['visibleChars']} of {shown['totalChars']} characters of the main text are visible", STATIC)

    # -- links ------------------------------------------------------------------------------

    def local_path(self, parts) -> str | None:
        """The path and query when the address is this site's, on the local server or under its public host."""
        if self.is_own_host(parts.netloc):
            return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        return None

    def status(self, url: str) -> tuple[int, str] | str:
        """(status, content type) of one GET with the 15 second limit, or the error when the request itself failed."""
        if self.no_offsite and not self.is_own_host(urlparse(url).netloc):
            # The second refusal, behind resolve_links(): this is the one function that
            # leaves for another host, so it refuses on its own. A flag that parses but
            # is wired nowhere else then still cannot reach another site.
            self.add("request", "", url, "--no-offsite was given, so it was not requested; that it reached the "
                     "request at all is a mistake in site_audit.py, not in the site")
            return "not requested: --no-offsite was given"
        if url not in self.status_cache:
            try:
                response = self.booted_context.request.get(url, timeout=OFFSITE_LIMIT_MS)
                self.status_cache[url] = (response.status, (response.headers or {}).get("content-type", ""))
                response.dispose()
            except PlaywrightError as error:
                text = one_line(str(error), 160)
                self.status_cache[url] = "timed out after 15 s" if "imeout" in text else text
        return self.status_cache[url]

    def ids_for(self, key: str, state: str) -> set[str] | None:
        """The ids of a page in one state. Routes were read while they were crawled."""
        cache = self.booted_ids if state == BOOTED else self.static_ids
        if key in cache:
            return cache[key]
        cache[key] = None
        context = self.booted_context if state == BOOTED else self.static_context
        page = self.open_page(context, key, f"{state} target")
        try:
            page.goto(self.base + key, wait_until="load", timeout=PAGE_LOAD_LIMIT_MS)
            if state == BOOTED:
                try:
                    page.wait_for_function(BOOTED_JS, timeout=BOOT_LIMIT_MS)
                except PlaywrightTimeoutError:
                    pass  # the ids are read from whatever the page shows
                page.wait_for_timeout(SETTLE_DELAY_MS)
            cache[key] = set(page.evaluate(IDS_JS))
        except PlaywrightError as error:
            self.note_unchecked(f"the ids of {key} could not be read ({one_line(str(error), 120)})", key)
        finally:
            self.close(page)
        self.report_events(key, f"{state} target")
        return cache[key]

    def resolve_links(self) -> None:
        """Check every link that was collected, each address once."""
        off_site: dict[str, list[dict]] = {}
        for ref in self.link_refs:
            route, state = ref["route"], ref["state"]
            href = ref["href"] or ""
            parts = urlparse(ref["url"])
            if parts.scheme == "mailto":
                addresses = [part.strip() for part in parts.path.split(",") if part.strip()]
                if not addresses or not all(MAILTO_SHAPE.match(address) for address in addresses):
                    self.add("link", route, href, "the mailto link has no proper address", state, ref["where"], href)
            elif parts.scheme == "tel":
                number = re.split(r"[;?]", parts.path)[0].strip()
                digits = re.sub(r"\D", "", number)
                if len(digits) < 6 or not TEL_SHAPE.match(number):
                    self.add("link", route, href, "the tel link has no proper number", state, ref["where"], href)
            elif parts.scheme in ("http", "https"):
                path = self.local_path(parts)
                if path is not None:
                    self.check_same_site(ref, parts, path)
                else:
                    off_site.setdefault(ref["url"], []).append(ref)
            else:
                self.note_unchecked(f"the link '{href}' uses the scheme '{parts.scheme}', which is not requested", route)
        for url, refs in off_site.items():
            if self.no_offsite:
                # The first refusal: the address is never handed to the request. One
                # unchecked line per address, whichever pages link to it.
                for ref in refs:
                    self.note_unchecked(f"the off-site link {url} was not requested: --no-offsite was given", ref["route"])
                continue
            self.check_off_site(url, refs)

    def check_same_site(self, ref: dict, parts, path: str) -> None:
        route, state = ref["route"], ref["state"]
        outcome = self.status(self.base + path)
        if isinstance(outcome, str):
            self.add("link", route, ref["href"], f"the same-site link could not be requested: {outcome}", state, ref["where"], ref["href"])
            return
        status, content_type = outcome
        if status != 200:
            self.add("link", route, ref["href"], f"the same-site link answered HTTP {status}", state, ref["where"], ref["href"])
            return
        gap = file_for(self.root, path)
        if gap:
            self.add("link", route, ref["href"], f"the local server answers 200, but {gap}; GitHub Pages answers 404 there",
                     state, ref["where"], ref["href"])
            return
        if not parts.fragment or "html" not in content_type:
            return
        identifier = unquote(parts.fragment)
        key = route_key(parts.path or "/")
        ids = self.ids_for(key, state)
        if ids is None:
            self.add("link", route, ref["href"], f"the page it points to ({key}) could not be opened to look for the id '{identifier}'", state, ref["where"], ref["href"])
        elif identifier not in ids:
            where = f"the booted page {key}" if state == BOOTED else f"the saved HTML of {key}"
            self.add("link", route, ref["href"], f"there is no element with id '{identifier}' on {where}", state, ref["where"], ref["href"])

    def check_off_site(self, url: str, refs: list[dict]) -> None:
        """One request for the address, whatever number of pages link to it."""
        if self.elapsed() > AUDIT_BUDGET_S + 30:
            for ref in refs:
                self.note_unchecked(f"the off-site link {url} was not requested: the time budget ran out", ref["route"])
            self.cut_short.append(f"the off-site link {url} was not requested")
            return
        outcome = self.status(url)
        if isinstance(outcome, str):
            print(f"off-site {url}: {outcome}", file=sys.stderr, flush=True)
            for ref in refs:
                self.note_unchecked(f"the off-site link {url} could not be requested: {outcome}", ref["route"])
            return
        print(f"off-site {url}: HTTP {outcome[0]}", file=sys.stderr, flush=True)
        for ref in refs:
            if outcome[0] in (404, 410):
                self.add("link", ref["route"], ref["href"], f"the off-site link answered HTTP {outcome[0]}", ref["state"], ref["where"], ref["href"])
            elif outcome[0] != 200:
                self.note_unchecked(f"the off-site link {url} answered HTTP {outcome[0]} (only 404 and 410 count as broken)", ref["route"])

    # -- source files -------------------------------------------------------------------------

    def source_for(self, defect: Defect) -> str:
        """The workspace-relative file that owns the problem, when route and target make that clear."""
        kind = defect.kind
        if kind == "prerender":
            return PRERENDER_FILE
        if kind == "diagram":
            if "renderer was unavailable" in defect.observed:
                if "mermaid.min.js" in defect.observed or "no usable global" in defect.observed:
                    return DIAGRAM_JS_FILE  # the renderer itself did not load
                return CV_DATA_FILE         # the renderer loaded and refused the diagram's source
            if "error text" in defect.observed:
                return CV_DATA_FILE
            return ""
        if kind in ("link", "image") and defect.needle:
            data = Sources.unique(defect.needle, self.sources.data)
            if data:
                return data
            only_saved = STATIC in defect.states and BOOTED not in defect.states
            if only_saved:
                return Sources.unique(defect.needle, self.sources.shell) or PRERENDER_FILE
            app = Sources.unique(defect.needle, self.sources.app)
            if app:
                return app
            if defect.where in CHROME:
                return LAYOUT_FILE
        if kind == "console":
            name = defect.target.split(":", 1)[0]
            if name.startswith(("js/", "kit/")) and (REPO_ROOT / "src" / "Cv.Web" / "wwwroot" / name).is_file():
                return f"src/Cv.Web/wwwroot/{name}"
        return ""

    # -- the whole audit ----------------------------------------------------------------------

    def read_routes(self) -> list[str]:
        sitemap = self.root / "sitemap.xml"
        if not sitemap.is_file():
            raise CrawlerError(f"there is no sitemap.xml in {self.root}")
        addresses = [html.unescape(address) for address in re.findall(r"<loc>\s*(.*?)\s*</loc>", sitemap.read_text(encoding="utf-8"), flags=re.S)]
        if not addresses:
            raise CrawlerError(f"sitemap.xml in {self.root} lists no address")
        self.site_host = urlparse(addresses[0]).netloc
        routes = []
        for address in addresses:
            parts = urlparse(address)
            route = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            if route not in routes:
                routes.append(route)
        if "/404.html" not in routes:
            routes.append("/404.html")
        return routes

    def run(self) -> int:
        self.routes = self.read_routes()
        self.serve()
        try:
            with sync_playwright() as playwright:
                self.browser = playwright.chromium.launch()
                try:
                    self.booted_context = self.browser.new_context(service_workers="block", viewport=VIEWPORT)
                    self.static_context = self.browser.new_context(service_workers="block", java_script_enabled=False, viewport=VIEWPORT)
                    for context in (self.booted_context, self.static_context):
                        context.route(HELD_BACK_URL, self.hold_back)
                    for route in self.routes:
                        if self.elapsed() > AUDIT_BUDGET_S:
                            self.note_unchecked(f"the route {route} was not audited: the time budget ran out", "")
                            self.cut_short.append(f"the route {route} was not audited")
                            continue
                        try:
                            self.crawl(route)
                            self.opened.append(route)
                        except PlaywrightError as error:
                            raise CrawlerError(f"no page could be opened for {route}: {error}") from error
                    try:
                        self.resolve_links()
                    except PlaywrightError as error:
                        raise CrawlerError(f"the links could not be checked: {error}") from error
                finally:
                    self.browser.close()
        finally:
            self.server.shutdown()
            self.server.server_close()
        return EXIT_CRAWLER_FAILED if self.cut_short else (EXIT_PROBLEMS if self.defects else EXIT_CLEAN)

    def result(self) -> dict:
        return {
            "routes": self.opened,
            "defects": [
                {"kind": d.kind, "route": d.route, "target": d.target, "observed": d.observed, "source": self.source_for(d)}
                for d in self.defects
            ],
            "unchecked": [
                message + (f" (on {', '.join(sorted(routes))})" if routes - {""} else "")
                for message, routes in self.unchecked.items()
            ],
        }


MAILTO_SHAPE = re.compile(r"^[^@\s<>,;:]+@[^@\s<>,;:]+\.[^@\s<>,;:]+$")
TEL_SHAPE = re.compile(r"^\+?[0-9().\-\s]+$")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # a quoted page text must not stop the report

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", nargs="?", type=Path, default=DEFAULT_FOLDER, help="the published wwwroot to audit")
    parser.add_argument("--json", type=Path, default=None, help="where to write the result; it is not written unless given")
    parser.add_argument("--no-offsite", action="store_true",
                        help="request no off-site link: each is listed as not requested instead")
    args = parser.parse_args()

    if PLAYWRIGHT_MISSING:
        print(f"site_audit: playwright is not installed (pip install playwright, then python -m playwright install chromium): {PLAYWRIGHT_MISSING}",
              file=sys.stderr)
        return EXIT_CRAWLER_FAILED

    started = time.monotonic()
    root = args.folder.resolve()
    if not root.is_dir():
        print(f"site_audit: {root} is not a folder", file=sys.stderr)
        return EXIT_CRAWLER_FAILED

    auditor = Auditor(root, started, no_offsite=args.no_offsite)
    try:
        code = auditor.run()
    except (CrawlerError, PlaywrightError) as error:
        print(f"site_audit: the crawl could not finish: {error}", file=sys.stderr)
        return EXIT_CRAWLER_FAILED

    result = auditor.result()
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for defect in result["defects"]:
        print(f"PROBLEM  {defect['kind']} | {defect['route']} | {defect['target']} | {defect['observed']}")
    for note in result["unchecked"]:
        print(f"UNCHECKED  {note}")
    verdict = "the crawler did not finish" if code == EXIT_CRAWLER_FAILED else ("the site is clean" if code == EXIT_CLEAN else "problems found")
    summary = (f"SUMMARY  {len(result['defects'])} problem{'s' if len(result['defects']) != 1 else ''}, "
               f"{len(result['unchecked'])} unchecked, {len(result['routes'])} route{'s' if len(result['routes']) != 1 else ''} audited, "
               f"{time.monotonic() - started:.0f} s: {verdict}")
    if args.json:
        summary += f"; written to {args.json}"
    print(summary)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
