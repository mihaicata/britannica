#!/usr/bin/env python3
"""Ingest the full 1911 Encyclopaedia Britannica from Wikisource into a local
SQLite FTS5 search index (britannica.db).

Run once:  python3 ingest.py
Quick test run:  python3 ingest.py --limit 200

- Downloads all ~40,000 article transcriptions from the English Wikisource API
  (public domain text, proofread by the Wikisource community).
- Polite client: identifies itself, batches 50 pages/request, sleeps between
  requests. Full run takes roughly 30-60 minutes depending on your connection.
- Resumable: re-running skips everything already downloaded.

No third-party dependencies (Python 3.8+ standard library only).
"""
import argparse
import bz2
import html
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

API = "https://en.wikisource.org/w/api.php"
PREFIX = "1911 Encyclopædia Britannica/"
USER_AGENT = "EB1911-local-RAG/1.0 (personal offline reader)"
DB_PATH = "britannica.db"
SLEEP = 5.0  # seconds between API requests (Wikisource throttles bursts past ~10-15 reqs)

# ---------------------------------------------------------------- API helpers

def api_get(params, retries=8):
    params = dict(params, format="json")
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:
            wait = min(2 ** attempt, 60)
            print(f"  ! {e} - retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError(f"API request failed after {retries} retries: {url}")


def list_all_titles():
    """Every mainspace subpage of the EB1911 root page."""
    titles, cont = [], None
    while True:
        params = {
            "action": "query", "list": "allpages", "apnamespace": 0,
            "apprefix": PREFIX, "aplimit": 500,
        }
        if cont:
            params["apcontinue"] = cont
        data = api_get(params)
        for p in data["query"]["allpages"]:
            titles.append(p["title"])
        cont = data.get("continue", {}).get("apcontinue")
        print(f"  listed {len(titles)} titles...", end="\r")
        if not cont:
            break
        time.sleep(SLEEP)
    print()
    return titles


def fetch_batch(titles):
    """title -> wikitext for up to 50 titles."""
    data = api_get({
        "action": "query", "prop": "revisions", "rvprop": "content",
        "rvslots": "main", "titles": "|".join(titles),
    })
    out = {}
    for page in data["query"]["pages"].values():
        try:
            out[page["title"]] = page["revisions"][0]["slots"]["main"]["*"]
        except (KeyError, IndexError):
            pass
    return out

# ------------------------------------------------------------------ XML dump
#
# The live API throttles hard once you're fetching tens of thousands of
# pages. A Wikimedia XML dump (dumps.wikimedia.org/enwikisource) contains
# every namespace-0 article *and* the underlying Page: proofread text in one
# file, so a single sequential read replaces the two-phase API fetch below
# with no per-page requests at all.

def _child(elem, localname):
    for c in elem:
        if c.tag.rsplit("}", 1)[-1] == localname:
            return c
    return None


def load_from_dump(path, limit=0):
    """Stream-parse a pages-articles.xml.bz2 dump into the same (raw article
    wikitext, raw Page: wikitext) shape fetch_batch() would have produced."""
    raw, page_raw = {}, {}
    root = None
    scanned = 0
    with bz2.open(path, "rb") as f:
        for event, elem in ET.iterparse(f, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = elem
                continue
            if elem.tag.rsplit("}", 1)[-1] != "page":
                continue
            scanned += 1
            title_el, ns_el = _child(elem, "title"), _child(elem, "ns")
            title = title_el.text if title_el is not None else ""
            ns = ns_el.text if ns_el is not None else ""
            rev = _child(elem, "revision")
            text_el = _child(rev, "text") if rev is not None else None
            text = text_el.text if text_el is not None else None
            if text:
                if ns == "0" and title.startswith(PREFIX) and not SKIP_RE.match(headword(title)):
                    raw[title] = text
                elif title.startswith("Page:EB1911"):
                    page_raw[title] = text
            elem.clear()
            root.clear()
            if scanned % 20000 == 0:
                print(f"  scanned {scanned} dump pages: {len(raw)} articles, "
                      f"{len(page_raw)} proofread pages found so far...", end="\r")
            if limit and len(raw) >= limit:
                break
    print(f"\n  scanned dump: {len(raw)} articles, {len(page_raw)} proofread pages found")
    return raw, page_raw

# ------------------------------------------------------- <pages> transclusion
#
# Most EB1911 article pages don't hold their text inline: they transclude it
# from the proofread "Page:" namespace via a self-closing <pages ... /> tag,
# e.g. <pages index="EB1911 - Volume 01.djvu" from="39" to="39"
# fromsection="s4" tosection="s4" />. A single scanned page (Page:X/39) often
# holds several headwords, each wrapped in its own <section begin="sN"/>...
# <section end="sN"/> block, so the tag's from/to-section pins down exactly
# which slice belongs to this article. We resolve these by batch-fetching the
# underlying Page: revisions (same 50-titles-per-request API) and splicing
# their text back into the article wikitext before the normal cleaner runs.

PAGES_TAG_RE = re.compile(r"<pages\b([^>]*?)/?>", re.I)
# Attribute values are usually quoted (from="39") but plenty of EB1911 pages
# use bare unquoted values (fromsection=Charlemagne, include=927-933).
ATTR_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|(\S+))')
SECTION_RE = re.compile(r'<section\s+begin="([^"]+)"\s*/>(.*?)<section\s+end="\1"\s*/>', re.S | re.I)


def _parse_page_list(spec):
    """"927-933" or "183-216,218" or "3" -> [927, 928, ..., 933]."""
    pages = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))
    return pages


def _pages_tag_attrs(tag_body):
    attrs = {m.group(1): (m.group(2) if m.group(2) is not None else m.group(3))
             for m in ATTR_RE.finditer(tag_body)}
    if "index" not in attrs:
        return None
    # Page range is given either as include="927-933"/"183-216,218" (~1/3 of
    # tags) or as separate from/to attributes.
    if attrs.get("include"):
        pages = _parse_page_list(attrs["include"])
    elif "from" in attrs:
        start = int(attrs["from"])
        pages = list(range(start, int(attrs.get("to", start)) + 1))
    else:
        return None
    if not pages:
        return None
    # onlysection picks one named section out of the range instead of a
    # from...to sweep; treat it as both boundaries of that same sweep.
    only = attrs.get("onlysection")
    return {
        "index": attrs["index"],
        "pages": pages,
        "fromsection": attrs.get("fromsection") or only,
        "tosection": attrs.get("tosection") or only,
    }


def needed_page_ids(wikitext):
    """Every (djvu index, page number) this article's <pages> tags reference."""
    ids = []
    for m in PAGES_TAG_RE.finditer(wikitext):
        attrs = _pages_tag_attrs(m.group(1))
        if attrs:
            ids.extend((attrs["index"], n) for n in attrs["pages"])
    return ids


def _page_body_sections(raw_wikitext):
    body = re.sub(r"<noinclude>.*?</noinclude>", "", raw_wikitext, flags=re.S | re.I)
    secs = {m.group(1): m.group(2) for m in SECTION_RE.finditer(body)}
    if secs:
        return secs, None
    return None, re.sub(r"<section[^>]*/?>", "", body)


def resolve_transclusions(wikitext, page_cache):
    """Replace each <pages .../> tag with the proofread text it points to."""
    def repl(m):
        attrs = _pages_tag_attrs(m.group(1))
        if not attrs:
            return ""
        parts = []
        first, last = attrs["pages"][0], attrs["pages"][-1]
        for n in attrs["pages"]:
            raw = page_cache.get((attrs["index"], n))
            if raw is None:
                continue
            secs, whole = _page_body_sections(raw)
            if secs is None:
                parts.append(whole)
                continue
            ids = list(secs.keys())
            lo = ids.index(attrs["fromsection"]) if n == first and attrs["fromsection"] in secs else 0
            hi = ids.index(attrs["tosection"]) if n == last and attrs["tosection"] in secs else len(ids) - 1
            parts.append("\n".join(secs[i] for i in ids[lo : hi + 1]))
        return "\n\n".join(parts)
    return PAGES_TAG_RE.sub(repl, wikitext)

# ------------------------------------------------------------ wikitext -> text

# templates whose (last) argument should be kept as plain text
KEEP_TPL = re.compile(
    r"^(sc|asc|smaller|larger|fine|fine print|nowrap|sp|"
    r"lang[^|]*|greek|polytonic|transl|sfrac|frac|e\.g\.|i\.e\.|"
    r"hws|hwe|sup|sub|overfloat left|float left|float right|center|c\.)$",
    re.I,
)

def _strip_templates(text):
    """Remove {{...}} (nested). Keep the content of harmless inline templates."""
    while True:
        # innermost templates first
        m = re.search(r"\{\{([^{}]*)\}\}", text)
        if not m:
            return text
        inner = m.group(1)
        parts = inner.split("|")
        name = parts[0].strip().lower()
        # "eb1911 lkpl" / "eb1911 article link" / "eb1911 fine print" etc. are
        # cross-reference/formatting wrappers around plain display text. The
        # bare "eb1911" header template is excluded: its named values (e.g.
        # other_projects) can contain nested [[wikt:a|a]]-style links whose
        # own "|" would otherwise get misread as extra positional args.
        if (name.startswith("eb1911 ") or KEEP_TPL.match(name)) and len(parts) > 1:
            # keep last non-named positional argument ("key = value", with or
            # without padding around "=", counts as named)
            args = [p for p in parts[1:] if not re.match(r"^\s*\w[\w ]*=", p)]
            repl = args[-1].strip() if args else ""
        else:
            repl = ""
        text = text[:m.start()] + repl + text[m.end():]


def _strip_links(text):
    # files/images/categories (may contain nested brackets)
    text = re.sub(r"\[\[(?:File|Image|Category)[^\[\]]*(?:\[\[[^\[\]]*\]\][^\[\]]*)*\]\]",
                  "", text, flags=re.I)
    # [[target|display]] -> display ; [[target]] -> target
    for _ in range(3):
        text = re.sub(r"\[\[[^\[\]|]*\|([^\[\]]*)\]\]", r"\1", text)
        text = re.sub(r"\[\[([^\[\]]*)\]\]", r"\1", text)
    # external links [url label] -> label
    text = re.sub(r"\[https?://\S*\s+([^\]]*)\]", r"\1", text)
    text = re.sub(r"\[https?://\S*\]", "", text)
    return text


def clean_wikitext(wikitext):
    t = wikitext
    t = re.sub(r"<!--.*?-->", "", t, flags=re.S)
    t = re.sub(r"<ref[^>/]*/>", "", t, flags=re.I)
    t = re.sub(r"<ref[^>]*>.*?</ref>", "", t, flags=re.S | re.I)
    t = re.sub(r"<(noinclude|includeonly)>.*?</\1>", "", t, flags=re.S | re.I)
    t = _strip_templates(t)
    t = _strip_links(t)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)            # remaining html tags
    t = t.replace("'''", "").replace("''", "")
    t = re.sub(r"^[=]+\s*(.*?)\s*[=]+\s*$", r"\1.", t, flags=re.M)  # headings
    t = re.sub(r"^[\*#:;]+\s*", "", t, flags=re.M)  # list markers
    t = html.unescape(t)
    t = re.sub(r"[ \t]+", " ", t)
    # Collapse single newlines (line-wrap artifacts from the original printed
    # page) into spaces, but keep blank-line gaps as real paragraph breaks —
    # both app.py and search.js split rendered passages on "\n\n".
    paras = re.split(r"\n[ \t]*\n", t)
    paras = [re.sub(r"\s*\n\s*", " ", p).strip() for p in paras]
    t = "\n\n".join(p for p in paras if p)
    return t.strip()

# --------------------------------------------------------------------- SQLite

def open_db(path=DB_PATH):
    db = sqlite3.connect(path)
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS articles(
            id INTEGER PRIMARY KEY,
            title TEXT UNIQUE,      -- article headword, e.g. "Abacus"
            page  TEXT,             -- full wikisource page title
            text  TEXT
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
            title, text, content='articles', content_rowid='id',
            tokenize='porter unicode61'
        );
        CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
            INSERT INTO fts(rowid, title, text) VALUES (new.id, new.title, new.text);
        END;
    """)
    return db


SKIP_RE = re.compile(
    r"^(Volume|Vol\.|Project|Errata|Preface|Dedication|Index\b|"
    r"List of contributors|Contributors|Preliminary)", re.I)

def headword(page_title):
    return page_title[len(PREFIX):]

# ----------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0,
                    help="only ingest the first N articles (for a quick test)")
    ap.add_argument("--from-dump", metavar="PATH",
                    help="build from a local enwikisource pages-articles.xml.bz2 "
                         "dump instead of the live API (no rate limits)")
    args = ap.parse_args()

    db = open_db()
    have = {r[0] for r in db.execute("SELECT page FROM articles")}
    print(f"{len(have)} articles already in {DB_PATH}")

    if args.from_dump:
        print(f"Reading {args.from_dump}...")
        raw, page_raw = load_from_dump(args.from_dump, limit=args.limit)
        todo = [t for t in raw if t not in have]
        page_cache = {}
        for ptitle, wt in page_raw.items():
            # "Page:EB1911 - Volume 01.djvu/39" -> ("EB1911 - Volume 01.djvu", 39)
            idx, _, n = ptitle[len("Page:"):].rpartition("/")
            if idx and n.isdigit():
                page_cache[(idx, int(n))] = wt
        print(f"{len(raw)} articles total, {len(todo)} to index")
    else:
        print("Listing all EB1911 pages on Wikisource...")
        titles = [t for t in list_all_titles() if not SKIP_RE.match(headword(t))]
        if args.limit:
            titles = titles[: args.limit]
        todo = [t for t in titles if t not in have]
        print(f"{len(titles)} articles total, {len(todo)} to download")

        # Phase 1: fetch each article's own wikitext (mostly just a pointer to
        # the proofread Page: text via a <pages> transclusion tag).
        raw = {}
        for i in range(0, len(todo), 50):
            raw.update(fetch_batch(todo[i : i + 50]))
            print(f"  fetched {min(i + 50, len(todo))}/{len(todo)} article pages...", end="\r")
            time.sleep(SLEEP)
        print()

        # Phase 2: batch-fetch the underlying proofread Page: revisions that
        # the <pages> tags point to (articles often share one scanned page).
        needed = sorted({pid for wt in raw.values() for pid in needed_page_ids(wt)})
        page_titles = [f"Page:{idx}/{n}" for idx, n in needed]
        print(f"{len(page_titles)} underlying proofread pages to fetch...")
        page_raw = {}
        for i in range(0, len(page_titles), 50):
            page_raw.update(fetch_batch(page_titles[i : i + 50]))
            print(f"  fetched {min(i + 50, len(page_titles))}/{len(page_titles)} proofread pages...", end="\r")
            time.sleep(SLEEP)
        print()
        page_cache = {
            (idx, n): page_raw[f"Page:{idx}/{n}"]
            for idx, n in needed if f"Page:{idx}/{n}" in page_raw
        }

    # Splice the resolved proofread text back into each article and clean it
    # to plain text.
    n = 0
    for i, page in enumerate(todo):
        wikitext = raw.get(page)
        if wikitext is None:
            continue
        text = clean_wikitext(resolve_transclusions(wikitext, page_cache))
        if len(text) < 40:            # redirects / empty stubs
            continue
        db.execute(
            "INSERT OR IGNORE INTO articles(title, page, text) VALUES (?,?,?)",
            (headword(page), page, text))
        n += 1
        if (i + 1) % 200 == 0:
            db.commit()
            print(f"  saved {n}/{i + 1}", end="\r")
    db.commit()
    print()

    db.execute("INSERT INTO fts(fts) VALUES('optimize')")
    db.commit()
    total = db.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    print(f"\nDone. {total} articles indexed in {DB_PATH}.")
    print("Start the app with:  python3 app.py")


if __name__ == "__main__":
    main()
