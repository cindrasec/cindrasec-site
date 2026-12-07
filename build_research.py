#!/usr/bin/env python3
"""
Build research/*.md into published article pages.

Why a hand-rolled converter instead of a markdown library: this site is
deliberately zero-dependency (see README) and the two writeups use a small,
known subset of markdown — surveyed before this was written, not guessed.
Anything outside that subset should fail loudly rather than render wrong, so
unknown constructs are left as literal text and caught by --check.

Two site constraints drive the output:
  * CSP is `style-src 'self'` — no inline <style> blocks. Article styling lives
    in styles.css alongside everything else.
  * CSP is `img-src 'self' data:` — the shields.io badges in the source would be
    blocked by the browser, so they are dropped and their information is carried
    by the article metadata line instead.

Usage:
    python3 build_research.py            # write pages
    python3 build_research.py --check    # verify output matches source
"""

from __future__ import annotations

import html
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent
SRC_DIR = ROOT / "research" / "src"
OUT_DIR = ROOT / "research"
SITE = "https://cindrasec.com"

# ---------------------------------------------------------------- inline pass

CODE_TOKEN = "\x00CODE%d\x00"
LINK_TOKEN = "\x00LINK%d\x00"


def _inline(text: str) -> str:
    """Inline markdown -> HTML. Code spans are extracted first so their contents
    are never treated as markup."""
    spans: list[str] = []

    def stash(m):
        spans.append(m.group(1))
        return CODE_TOKEN % (len(spans) - 1)

    text = re.sub(r"`([^`]+)`", stash, text)
    text = html.escape(text, quote=False)

    # Images are dropped entirely: every one in these sources is an external
    # shields.io badge, which img-src 'self' data: would block anyway.
    text = re.sub(r"!\[[^\]]*\]\((?:[^()]|\([^()]*\))*\)", "", text)

    def link(m):
        label, href = m.group(1), m.group(2)
        external = href.startswith("http") and "cindrasec.com" not in href
        rel = ' target="_blank" rel="noopener noreferrer"' if external else ""
        return f'<a href="{html.escape(href, quote=True)}"{rel}>{label}</a>'

    # Markdown links become anchors and are set aside, so the bare-URL pass
    # below cannot see a URL that is already inside an href or a label.
    anchors: list[str] = []

    def stash_link(m):
        anchors.append(link(m))
        return LINK_TOKEN % (len(anchors) - 1)

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", stash_link, text)

    # Bare URLs. GitHub autolinks them, so in the writeups repo they are links;
    # this converter did not, so on the site they rendered as dead text — five
    # of them, including the line under "🎥 Proof" in the IAM writeup, which on
    # GitHub embeds the screen recording and here was an unclickable string.
    # Trailing sentence punctuation is left outside the link.
    def autolink(m):
        url = m.group(0)
        tail = ""
        while url and url[-1] in ".,;:!?":
            url, tail = url[:-1], url[-1] + tail
        href = html.escape(html.unescape(url), quote=True)
        return (f'<a href="{href}" target="_blank" rel="noopener noreferrer">{url}</a>{tail}')

    text = re.sub(r"(?<![\w/])https?://[^\s<>\"]+", autolink, text)

    for i, anchor in enumerate(anchors):
        text = text.replace(LINK_TOKEN % i, anchor)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", text)

    for i, code in enumerate(spans):
        text = text.replace(CODE_TOKEN % i, f"<code>{html.escape(code, quote=False)}</code>")
    return text


# ----------------------------------------------------------------- block pass

# Every horizontally scrolling wrapper is a keyboard stop. On a phone a code
# block or wide table overflows, and a region that scrolls but cannot take focus
# cannot be scrolled from a keyboard at all (WCAG 2.1.1) — axe flagged it on
# every post at 390px. role=region plus a label is what makes the extra tab stop
# announce itself as something to scroll rather than an unexplained pause.
SCROLL_ATTRS = 'class="prose-scroll" tabindex="0" role="region" aria-label="%s"'


def _table(rows: list[str]) -> str:
    def cells(line):
        return [c.strip() for c in line.strip().strip("|").split("|")]

    head = cells(rows[0])
    body = [cells(r) for r in rows[2:]]  # rows[1] is the --- separator
    out = [f'<div {SCROLL_ATTRS % "Data table"}><table>', "<thead><tr>"]
    out += [f"<th>{_inline(c)}</th>" for c in head]
    out.append("</tr></thead><tbody>")
    for row in body:
        out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def to_html(md: str) -> str:
    lines = md.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]

        # fenced code — copied verbatim, never parsed
        if line.startswith("```"):
            lang = line[3:].strip()
            buf = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            cls = f' class="lang-{html.escape(lang, quote=True)}"' if lang else ""
            body = html.escape("\n".join(buf), quote=False)
            out.append(f'<div {SCROLL_ATTRS % "Code sample"}><pre><code{cls}>{body}</code></pre></div>')
            continue

        if re.match(r"^---+\s*$", line):
            out.append("<hr>")
            i += 1
            continue

        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            lvl = len(m.group(1))
            # The source's own `# Title` is stripped by strip_front_matter and
            # re-rendered as the page <h1>, so the body already starts at `##`.
            # Map levels straight through: `##` -> h2, `###` -> h3. Demoting here
            # would jump h1 -> h3 and skip a level, which breaks the document
            # outline for screen readers and weakens the section signal for search.
            tag = f"h{min(lvl, 6)}"
            text = _inline(m.group(2))
            slug = re.sub(r"[^a-z0-9]+", "-", m.group(2).lower()).strip("-")
            out.append(f'<{tag} id="{slug}">{text}</{tag}>')
            i += 1
            continue

        if line.startswith("|"):
            buf = []
            while i < len(lines) and lines[i].startswith("|"):
                buf.append(lines[i])
                i += 1
            out.append(_table(buf) if len(buf) >= 2 else "")
            continue

        if line.startswith("> "):
            buf = []
            while i < len(lines) and lines[i].startswith(">"):
                buf.append(lines[i].lstrip(">").strip())
                i += 1
            out.append(f"<blockquote>{_inline(' '.join(buf))}</blockquote>")
            continue

        m = re.match(r"^(\s*)([-*])\s+(.*)$", line)
        if m:
            buf = []
            while i < len(lines) and re.match(r"^\s*[-*]\s+", lines[i]):
                buf.append(re.sub(r"^\s*[-*]\s+", "", lines[i]))
                i += 1
            items = "".join(f"<li>{_inline(b)}</li>" for b in buf)
            out.append(f"<ul>{items}</ul>")
            continue

        if re.match(r"^\d+\.\s+", line):
            buf = []
            while i < len(lines) and re.match(r"^\d+\.\s+", lines[i]):
                buf.append(re.sub(r"^\d+\.\s+", "", lines[i]))
                i += 1
            items = "".join(f"<li>{_inline(b)}</li>" for b in buf)
            out.append(f"<ol>{items}</ol>")
            continue

        if line.strip():
            buf = []
            while i < len(lines) and lines[i].strip() and not re.match(
                r"^(#{1,4}\s|```|\||>\s|\s*[-*]\s|\d+\.\s|---+\s*$)", lines[i]
            ):
                buf.append(lines[i].strip())
                i += 1
            out.append(f"<p>{_inline(' '.join(buf))}</p>")
            continue

        i += 1
    return _number_regions("\n".join(x for x in out if x))


def _number_regions(html_out: str) -> str:
    """Give each scroll region on a page a distinct accessible name.

    Making the wrappers role=region (see SCROLL_ATTRS) left the IAM writeup
    with several landmarks all called "Code sample", and landmarks that share
    a role and a name are indistinguishable in a screen reader's landmark
    list (axe: landmark-unique). A page with one keeps the plain label; a page
    with several numbers them, "Code sample 2 of 4", which also tells the
    listener how many remain.
    """
    for label in ("Code sample", "Data table"):
        token = f'aria-label="{label}"'
        total = html_out.count(token)
        if total < 2:
            continue
        parts = html_out.split(token)
        html_out = parts[0] + "".join(
            f'aria-label="{label} {i} of {total}"' + rest
            for i, rest in enumerate(parts[1:], start=1)
        )
    return html_out


# ------------------------------------------------------------------- metadata

def published_date(slug: str, fallback: str | None = None) -> str:
    """The publication date a research slug names.

    A slug may date itself to the day (2026-09-15-title) or only to the month
    (2026-05-title). Month precision came first and is kept: those two writeups
    are named for when the work happened, and a day would be invented. A
    day-precise slug is taken at face value, because this feeds both the
    article's schema.org datePublished and the sitemap's lastmod, and a piece
    published on the 15th should not claim the 1st. The month branch only
    matches when the slug carries no day, so existing pages are unaffected.

    build.py imports this rather than keeping its own copy. It had one, and the
    two drifted the moment day precision was added here: the page said
    2026-09-15 while the sitemap it generated said 2026-09-01, for the same URL.
    """
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:-|$)", slug)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.match(r"^(\d{4})-(\d{2})", slug)
    if m:
        return f"{m.group(1)}-{m.group(2)}-01"
    return fallback or date.today().isoformat()


def parse_meta(md: str, slug: str) -> dict:
    title = re.search(r"^#\s+(.*)$", md, re.M).group(1).strip()
    sub = re.search(r"^\*\*(.+?)\*\*\s*$", md, re.M)
    summary = re.sub(r"[*_`]", "", sub.group(1)).strip() if sub else ""
    return {"title": title, "summary": summary,
            "published": published_date(slug), "slug": slug}


def strip_front_matter(md: str) -> str:
    """Drop the source-repo header: the H1, the bold standfirst, the translation
    link row and the badge block. All four are re-expressed by the page template
    or dropped by policy, and leaving them would duplicate the header."""
    md = re.sub(r"^#\s+.*$", "", md, count=1, flags=re.M)
    md = re.sub(r"^\*\*.+?\*\*\s*$", "", md, count=1, flags=re.M)
    md = re.sub(r"^\*\*🌐[^\n]*$", "", md, flags=re.M)
    md = re.sub(r"^(?:!\[[^\]]*\]\((?:[^()]|\([^()]*\))*\)\s*)+$", "", md, flags=re.M)
    return md.lstrip("\n")


# ------------------------------------------------------------------- template

def page(meta: dict, body: str, others: list[dict]) -> str:
    url = f"{SITE}/research/{meta['slug']}/"
    # @graph, not a bare TechArticle, so the breadcrumb trail is a sibling
    # entity rather than nested inside the article. The healthcare pages
    # already ship BreadcrumbList and Search Console reports it as a valid
    # enhancement there; the research pages — the ones Google actually indexes
    # and ranks — had none, so the section they belong to was left for a
    # crawler to infer from the URL.
    schema = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "TechArticle",
                "headline": meta["title"],
                "description": meta["summary"],
                "datePublished": meta["published"],
                "inLanguage": "en",
                "mainEntityOfPage": {"@type": "WebPage", "@id": url},
                "author": {
                    "@type": "Person",
                    "name": "Md. Azmol Haque Rony",
                    "jobTitle": "Founder, Cindrasec",
                    "url": SITE,
                },
                "publisher": {
                    "@type": "Organization",
                    "name": "Cindrasec",
                    "url": SITE,
                    "logo": {"@type": "ImageObject", "url": f"{SITE}/icon-512.png"},
                },
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1,
                     "name": "Cindrasec", "item": f"{SITE}/"},
                    {"@type": "ListItem", "position": 2,
                     "name": "Research", "item": f"{SITE}/research/"},
                    {"@type": "ListItem", "position": 3,
                     "name": meta["title"], "item": url},
                ],
            },
        ],
    }
    esc_t = html.escape(meta["title"], quote=True)
    esc_s = html.escape(meta["summary"], quote=True)

    # Every post linked out to / and /research/ and nothing else, so a reader
    # arriving on one from a search result had no path to the other two and
    # the only internal links between articles were whatever a writeup
    # happened to mention in its own prose. Generated from the same metadata
    # the index page uses, so a new writeup joins the trail by existing.
    more = ""
    if others:
        items = "\n".join(
            f"""      <li class="research-item">
        <a class="research-item-link" href="/research/{o['slug']}/">
          <h3>{html.escape(o['title'], quote=False)}</h3>
          <p>{html.escape(o['summary'], quote=False)}</p>
          <span class="research-item-date">{o['published']}</span>
        </a>
      </li>"""
            for o in others
        )
        more = f"""  <nav class="prose-more" aria-labelledby="more-research">
    <h2 id="more-research">More research</h2>
    <ul class="research-list">
{items}
    </ul>
  </nav>
"""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' https://www.googletagmanager.com; style-src 'self'; img-src 'self' data: https://www.google-analytics.com https://*.google-analytics.com; font-src 'self'; connect-src 'self' https://www.google-analytics.com https://*.google-analytics.com https://*.analytics.google.com https://www.googletagmanager.com; form-action 'self'; base-uri 'self'; object-src 'none'; manifest-src 'self'; upgrade-insecure-requests">
<meta name="referrer" content="strict-origin-when-cross-origin">
<!-- Google Analytics 4. The bootstrap lives in /analytics.js rather than inline
     because script-src is 'self' with no 'unsafe-inline' and there is no server
     here to mint a nonce — an inline block would be refused and the tag would
     collect nothing while appearing installed. -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-G55N8ZL68Z"></script>
<script src="/analytics.js" defer></script>
<title>{esc_t} — Cindrasec Research</title>
<meta name="description" content="{esc_s}">
<link rel="canonical" href="{url}">
<link rel="alternate" type="application/atom+xml" title="Cindrasec Research" href="/feed.xml">
<meta property="og:type" content="article">
<meta property="og:title" content="{esc_t}">
<meta property="og:description" content="{esc_s}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{SITE}/og-image.png">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc_t}">
<meta name="twitter:description" content="{esc_s}">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/manifest.json">
<link rel="preload" href="/fonts/space-grotesk-var.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="/fonts/inter-var.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/styles.css">
<script type="application/ld+json">{json.dumps(schema, indent=2)}</script>
</head>
<body class="research-body">
<a class="skip-link" href="#article">Skip to content</a>
<header class="research-head">
  <div class="wrap research-head-inner">
    <a class="research-brand" href="/">CINDRA<span>SEC</span></a>
    <nav class="research-nav">
      <a href="/research/">Research</a>
      <a href="/#services">Services</a>
      <a href="/#contact">Contact</a>
    </nav>
  </div>
</header>
<main class="wrap prose" id="article">
  <p class="prose-kicker"><a href="/research/">Research</a> · Published {meta['published']}</p>
  <h1>{esc_t}</h1>
  <p class="prose-standfirst">{esc_s}</p>
  <article>
{body}
  </article>
{more}  <aside class="prose-cta">
    <p><strong>This is the kind of question Cindrasec answers for clients.</strong>
    If you are shipping an LLM feature, an agent, or an MCP server and want to know
    how it behaves under adversarial input — measured, not guessed —
    <a href="/#contact">get in touch</a>.</p>
  </aside>
</main>
<footer class="research-foot">
  <div class="wrap">
    <p>© Cindrasec · Dhaka, Bangladesh ·
       <a href="/">cindrasec.com</a> ·
       <a href="/.well-known/security.txt">security.txt</a></p>
    <p class="research-foot-note">Tested against our own systems, or under a signed
       Rules of Engagement. Authorized use only.</p>
  </div>
</footer>
</body>
</html>
"""


def index_page(metas: list[dict]) -> str:
    items = "\n".join(
        f"""    <li class="research-item">
      <a class="research-item-link" href="/research/{m['slug']}/">
        <h2>{html.escape(m['title'], quote=False)}</h2>
        <p>{html.escape(m['summary'], quote=False)}</p>
        <span class="research-item-date">{m['published']}</span>
      </a>
    </li>"""
        for m in metas
    )
    schema = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "CollectionPage",
                "name": "Cindrasec Research",
                "description": "Measured security research on AI/LLM systems and exposed attack surface.",
                "url": f"{SITE}/research/",
                "hasPart": [
                    {
                        "@type": "TechArticle",
                        "headline": m["title"],
                        "url": f"{SITE}/research/{m['slug']}/",
                        "datePublished": m["published"],
                    }
                    for m in metas
                ],
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1,
                     "name": "Cindrasec", "item": f"{SITE}/"},
                    {"@type": "ListItem", "position": 2,
                     "name": "Research", "item": f"{SITE}/research/"},
                ],
            },
        ],
    }
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' https://www.googletagmanager.com; style-src 'self'; img-src 'self' data: https://www.google-analytics.com https://*.google-analytics.com; font-src 'self'; connect-src 'self' https://www.google-analytics.com https://*.google-analytics.com https://*.analytics.google.com https://www.googletagmanager.com; form-action 'self'; base-uri 'self'; object-src 'none'; manifest-src 'self'; upgrade-insecure-requests">
<meta name="referrer" content="strict-origin-when-cross-origin">
<!-- Google Analytics 4. Bootstrap in /analytics.js, not inline — script-src is
     'self' and an inline block would be refused. -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-G55N8ZL68Z"></script>
<script src="/analytics.js" defer></script>
<title>Research — Cindrasec</title>
<meta name="description" content="Measured security research from Cindrasec: prompt-injection resistance, exposed attack surface, and disclosure writeups. Methods and limitations stated in full.">
<link rel="canonical" href="{SITE}/research/">
<link rel="alternate" type="application/atom+xml" title="Cindrasec Research" href="/feed.xml">
<meta property="og:type" content="website">
<meta property="og:title" content="Research — Cindrasec">
<meta property="og:description" content="Measured security research on AI/LLM systems and exposed attack surface.">
<meta property="og:url" content="{SITE}/research/">
<meta property="og:image" content="{SITE}/og-image.png">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<link rel="manifest" href="/manifest.json">
<link rel="preload" href="/fonts/space-grotesk-var.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="/fonts/inter-var.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="/styles.css">
<script type="application/ld+json">{json.dumps(schema, indent=2)}</script>
</head>
<body class="research-body">
<a class="skip-link" href="#main">Skip to content</a>
<header class="research-head">
  <div class="wrap research-head-inner">
    <a class="research-brand" href="/">CINDRA<span>SEC</span></a>
    <nav class="research-nav">
      <a href="/research/" aria-current="page">Research</a>
      <a href="/#services">Services</a>
      <a href="/#contact">Contact</a>
    </nav>
  </div>
</header>
<main class="wrap prose" id="main">
  <h1>Research</h1>
  <p class="prose-standfirst">Measured work, with the method and the limits stated in
  full. A number without its confidence interval is marketing; a finding without its
  reproduction steps is an anecdote. Everything here is reproducible on commodity
  hardware, and everything was tested against our own systems or under authorization.</p>
  <p class="research-feed"><a href="/feed.xml">Subscribe by Atom feed</a></p>
  <ul class="research-list">
{items}
  </ul>
</main>
<footer class="research-foot">
  <div class="wrap">
    <p>© Cindrasec · Dhaka, Bangladesh ·
       <a href="/">cindrasec.com</a> ·
       <a href="/.well-known/security.txt">security.txt</a></p>
  </div>
</footer>
</body>
</html>
"""


# ----------------------------------------------------------------------- main

def feed(metas: list[dict]) -> str:
    """An Atom feed of the research section.

    A site that publishes security research and offers no feed asks every
    reader who wants the next one to remember to come back. Feeds are also
    how aggregators and other researchers follow a small site that search
    has not ranked yet, which is this site's actual situation.

    <updated> is the newest post's date, never today's: deriving it from the
    clock would rewrite the file on every build and make --check fail on any
    day nothing was published. Atom requires a timestamp, and the posts carry
    only dates, so midnight UTC stands in — honest to the day, which is all
    the slug records.
    """
    newest = max((m["published"] for m in metas), default=date.today().isoformat())
    entries = "\n".join(
        f"""  <entry>
    <title>{html.escape(m['title'], quote=False)}</title>
    <link href="{SITE}/research/{m['slug']}/"/>
    <id>tag:cindrasec.com,{m['published'][:4]}:research/{m['slug']}</id>
    <updated>{m['published']}T00:00:00Z</updated>
    <summary>{html.escape(m['summary'], quote=False)}</summary>
    <author><name>Md. Azmol Haque Rony</name></author>
  </entry>"""
        for m in metas
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Cindrasec Research</title>
  <subtitle>Measured security research on AI/LLM systems and exposed attack surface.</subtitle>
  <link href="{SITE}/feed.xml" rel="self"/>
  <link href="{SITE}/research/"/>
  <id>tag:cindrasec.com,2026:research</id>
  <updated>{newest}T00:00:00Z</updated>
  <author><name>Md. Azmol Haque Rony</name></author>
{entries}
</feed>
"""


def build() -> dict[Path, str]:
    # Parsed up front, because a post's "More research" list needs the metadata
    # of every other post before any page can be rendered.
    posts = []
    for md_path in sorted(SRC_DIR.glob("*.md"), reverse=True):
        raw = md_path.read_text(encoding="utf-8")
        posts.append((parse_meta(raw, md_path.stem), to_html(strip_front_matter(raw))))

    metas = [meta for meta, _ in posts]
    files: dict[Path, str] = {}
    for meta, body in posts:
        others = [m for m in metas if m["slug"] != meta["slug"]]
        files[OUT_DIR / meta["slug"] / "index.html"] = page(meta, body, others)
    files[OUT_DIR / "index.html"] = index_page(metas)
    files[ROOT / "feed.xml"] = feed(metas)
    return files


def main() -> int:
    check = "--check" in sys.argv
    files = build()
    drift = []
    for path, content in files.items():
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                drift.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            print(f"  {path.relative_to(ROOT)}: {len(content):,} bytes")
    if check:
        if drift:
            print("research output is STALE:", ", ".join(drift))
            return 1
        print("research output is in sync with research/src/*.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
