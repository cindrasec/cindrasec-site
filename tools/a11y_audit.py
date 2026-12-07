#!/usr/bin/env python3
"""Accessibility and narrow-viewport audit, in a real browser.

WHY THIS EXISTS
---------------
check_site.py reads files. It cannot see contrast, landmark structure,
keyboard reachability or layout, and every one of those was broken on the
live site while it passed: a 4.2:1 footer note, a link told apart only by
colour, code blocks and price tables that scrolled but could not be reached
by keyboard, content outside every landmark, and a References list whose
bare URL pushed one article 40px wider than a phone. All of it was found by
loading the pages in Chromium — once, by hand, from a scratch directory.
This makes that run on every push.

WHAT IT CHECKS
--------------
1. axe-core, WCAG 2.0/2.1/2.2 A and AA plus best-practice, every page, at
   desktop and phone width. Any violation fails.
2. Horizontal overflow at 320px and 390px. The URL bug above was invisible
   to a pass run at exactly 400px, so the narrowest common phones are
   tested directly.

Pages come from sitemap.xml plus 404.html, so a new page is audited by
existing, the same way a new writeup reaches the feed.

CSP is bypassed for the axe pass only: axe has to be injected as a script
and script-src 'self' would refuse it. The overflow pass runs with CSP on.

USAGE
-----
    pip install playwright==1.65.2 && python -m playwright install chromium
    npm install --prefix /tmp/axe axe-core@4.14.1
    AXE_PATH=/tmp/axe/node_modules/axe-core/axe.min.js python3 tools/a11y_audit.py

CHROME_PATH may point at a preinstalled Chromium instead of Playwright's.
This is a CI tool; the site itself stays dependency-free.
"""
import functools
import http.server
import os
import re
import socketserver
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AXE = Path(os.environ.get("AXE_PATH", "node_modules/axe-core/axe.min.js"))
TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]

# .reveal sections sit at opacity 0 until scrolled into view, and axe would
# measure contrast against invisible text and report it as "incomplete"
# rather than pass or fail. Scroll the whole page first.
REVEAL_ALL = """async () => {
  for (let y = 0; y < document.body.scrollHeight; y += 400) {
    window.scrollTo(0, y); await new Promise(r => setTimeout(r, 40));
  }
  window.scrollTo(0, 0); await new Promise(r => setTimeout(r, 400));
}"""

# Content that sits inside its own scroll container is allowed to be wide;
# only the page itself must not scroll sideways.
OVERFLOW_CULPRITS = """() => {
  const vw = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth <= vw + 1) return [];
  // Stop below <body>: styles.css gives body overflow-x:hidden, which is the
  // page itself, not a scroll container — counting it excused everything.
  // That rule also masks this bug on desktop by clipping the overflow instead
  // of scrolling it; mobile browsers commonly scroll regardless.
  const scrolls = e => { for (let p = e.parentElement;
      p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX;
      if (o === 'auto' || o === 'scroll' || o === 'hidden') return true; } return false; };
  // Two ways to spill: the element's box is too wide, or its box fits and its
  // text does not (a long URL in a list item — the bug this check exists for,
  // which a box-only test reports as just "body").
  const bad = [...document.querySelectorAll('body *')]
    .filter(e => !scrolls(e) && (e.getBoundingClientRect().right > vw + 1 ||
             (getComputedStyle(e).overflowX === 'visible' && e.scrollWidth > e.clientWidth + 1 &&
              e.clientWidth > 0)));
  const leaves = bad.filter(e => !bad.some(o => o !== e && e.contains(o)));
  return (leaves.length ? leaves : [document.body]).slice(0, 3).map(e =>
    e.tagName.toLowerCase() + ' "' + e.textContent.trim().slice(0, 50) + '"');
}"""


def pages():
    sitemap = (ROOT / "sitemap.xml").read_text(encoding="utf-8")
    paths = ["/" + p for p in re.findall(r"<loc>https://cindrasec\.com/([^<]*)</loc>", sitemap)]
    return paths + ["/404.html"]


class _Handler(http.server.SimpleHTTPRequestHandler):
    csp = None

    def end_headers(self):
        if self.csp:
            self.send_header("Content-Security-Policy", self.csp)
        super().end_headers()

    def log_message(self, *a):
        pass


def _edge_csp():
    body = (ROOT / "_headers").read_text(encoding="utf-8").split("\n/*\n", 1)[1]
    for line in body.splitlines():
        if line.strip().startswith("Content-Security-Policy:"):
            return line.split(":", 1)[1].strip()
    return None


def main():
    from playwright.sync_api import sync_playwright

    if not AXE.exists():
        print(f"axe-core not found at {AXE}; set AXE_PATH", file=sys.stderr)
        return 2

    handler = type("H", (_Handler,), {"csp": _edge_csp()})
    srv = socketserver.TCPServer(("127.0.0.1", 0), functools.partial(handler, directory=str(ROOT)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    failures = []

    with sync_playwright() as p:
        kw = {"executable_path": os.environ["CHROME_PATH"]} if os.environ.get("CHROME_PATH") else {}
        browser = p.chromium.launch(**kw)

        for width, label in ((1280, "desktop"), (390, "phone")):
            ctx = browser.new_context(viewport={"width": width, "height": 860}, bypass_csp=True)
            for path in pages():
                pg = ctx.new_page()
                pg.goto(base + path, wait_until="load")
                pg.evaluate(REVEAL_ALL)
                pg.add_script_tag(path=str(AXE))
                result = pg.evaluate(
                    "tags => axe.run(document, {runOnly: {type: 'tag', values: tags}})", TAGS)
                for v in result["violations"]:
                    where = ", ".join(" ".join(n["target"]) for n in v["nodes"][:3])
                    failures.append(f"[{label}] {path}: {v['id']} ({v['impact']}) — {v['help']} — {where}")
                pg.close()
            ctx.close()

        for width in (320, 390):
            ctx = browser.new_context(viewport={"width": width, "height": 800})
            for path in pages():
                pg = ctx.new_page()
                pg.goto(base + path, wait_until="load")
                culprits = pg.evaluate(OVERFLOW_CULPRITS)
                if culprits:
                    failures.append(f"[{width}px] {path}: page scrolls sideways — {'; '.join(culprits)}")
                pg.close()
            ctx.close()
        browser.close()
    srv.shutdown()

    n = len(pages())
    if failures:
        print(f"{len(failures)} accessibility/layout problem(s) across {n} pages:\n")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"no axe violations and no sideways scrolling across {n} pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
