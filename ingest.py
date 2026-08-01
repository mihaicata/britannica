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
import html
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

API = "https://en.wikisource.org/w/api.php"
PREFIX = "1911 Encyclopædia Britannica/"
USER_AGENT = "EB1911-local-RAG/1.0 (personal offline reader)"
DB_PATH = "britannica.db"
SLEEP = 0.4  # seconds between API requests

# ---------------------------------------------------------------- API helpers

def api_get(params, retries=5):
    params = dict(params, format="json")
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:
            wait = 2 ** attempt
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

# ------------------------------------------------------------ wikitext -> text

# templates whose (last) argument should be kept as plain text
KEEP_TPL = re.compile(
    r"^(sc|asc|smaller|larger|fine|eb1911 fine print|fine print|nowrap|sp|"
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
        if KEEP_TPL.match(name) and len(parts) > 1:
            # keep last non-named positional argument
            args = [p for p in parts[1:] if "=" not in p.split(" ")[0]]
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
    t = re.sub(r"\n{3,}", "\n\n", t)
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
    args = ap.parse_args()

    db = open_db()
    have = {r[0] for r in db.execute("SELECT page FROM articles")}
    print(f"{len(have)} articles already in {DB_PATH}")

    print("Listing all EB1911 pages on Wikisource...")
    titles = [t for t in list_all_titles() if not SKIP_RE.match(headword(t))]
    if args.limit:
        titles = titles[: args.limit]
    todo = [t for t in titles if t not in have]
    print(f"{len(titles)} articles total, {len(todo)} to download")

    n = 0
    for i in range(0, len(todo), 50):
        batch = todo[i : i + 50]
        for page, wikitext in fetch_batch(batch).items():
            text = clean_wikitext(wikitext)
            if len(text) < 40:            # redirects / empty stubs
                continue
            db.execute(
                "INSERT OR IGNORE INTO articles(title, page, text) VALUES (?,?,?)",
                (headword(page), page, text))
            n += 1
        db.commit()
        done = min(i + 50, len(todo))
        print(f"  downloaded {done}/{len(todo)}  (saved {n})", end="\r")
        time.sleep(SLEEP)

    db.execute("INSERT INTO fts(fts) VALUES('optimize')")
    db.commit()
    total = db.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    print(f"\nDone. {total} articles indexed in {DB_PATH}.")
    print("Start the app with:  python3 app.py")


if __name__ == "__main__":
    main()
