#!/usr/bin/env python3
"""Local web app: converse (text or voice) with the 1911 Encyclopaedia Britannica.

Retrieval-only RAG: BM25 full-text search (SQLite FTS5) over the whole
encyclopedia, then best-passage extraction. No API keys, fully offline.

Run:  python3 app.py   ->  http://localhost:8011
"""
import json
import os
import re
import sqlite3
import sys
import threading
import traceback
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = int(os.environ.get("PORT", 8011))
ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT, "britannica.db")

STOPWORDS = set("""a an and are as at be by for from has have how i in is it its
of on or that the this to was were what when where which who whom why will with
you your me my we our did do does about tell say said explain describe give
please can could would should there their they them he she his her""".split())

QUESTION_PREFIX = re.compile(
    r"^(who|what|when|where|why|how|which|whose|whom)\s+(is|are|was|were|did|"
    r"does|do|has|have|had)\s+", re.I)


_local = threading.local()

def get_db():
    """One SQLite connection per thread (server is multi-threaded)."""
    if not os.path.exists(DB_PATH):
        sys.exit("britannica.db not found - run `python3 ingest.py` first.")
    if not hasattr(_local, "db"):
        _local.db = sqlite3.connect(DB_PATH)
    return _local.db


def extract_terms(q):
    q = QUESTION_PREFIX.sub("", q.strip().lower())
    words = re.findall(r"[a-zà-ÿ0-9']+", q)
    terms = [w for w in words if w not in STOPWORDS and len(w) > 1]
    return terms or words


def fts_query(terms):
    quoted = ['"%s"' % t.replace('"', "") for t in terms]
    return " OR ".join(quoted)


def best_passages(text, terms, max_passages=2, max_len=900):
    """Score paragraphs by query-term coverage; return the best ones in order."""
    paras = [p.strip() for p in text.split("\n\n") if len(p.strip()) > 60]
    if not paras:
        paras = [text[:max_len]]
    tset = set(terms)

    def score(p):
        pl = p.lower()
        hits = sum(1 for t in tset if t in pl)
        # prefer earlier paragraphs on ties (lead paragraph defines the topic)
        return hits

    ranked = sorted(range(len(paras)), key=lambda i: (-score(paras[i]), i))
    chosen = sorted(ranked[:max_passages])
    out = []
    for i in chosen:
        p = paras[i]
        if len(p) > max_len:
            p = p[:max_len].rsplit(" ", 1)[0] + " …"
        out.append(p)
    return out


class Api:
    def __init__(self):
        self.count = get_db().execute("SELECT COUNT(*) FROM articles").fetchone()[0]

    def ask(self, q):
        db = get_db()
        terms = extract_terms(q)
        if not terms:
            return {"answer": "Ask me something — I hold the entire 1911 "
                              "Encyclopædia Britannica.", "sources": []}

        rows = []
        # 1. exact / prefix title match gets top priority
        joined = " ".join(terms)
        rows += db.execute(
            "SELECT id,title,page,text FROM articles WHERE title = ? COLLATE NOCASE "
            "LIMIT 1", (joined,)).fetchall()
        # 2. BM25 over title (weighted 8x) + body
        try:
            rows += db.execute(
                "SELECT a.id, a.title, a.page, a.text "
                "FROM fts JOIN articles a ON a.id = fts.rowid "
                "WHERE fts MATCH ? ORDER BY bm25(fts, 8.0, 1.0) LIMIT 6",
                (fts_query(terms),)).fetchall()
        except sqlite3.OperationalError:
            pass

        seen, results = set(), []
        for id_, title, page, text in rows:
            if id_ in seen:
                continue
            seen.add(id_)
            results.append((title, page, text))
            if len(results) >= 4:
                break

        if not results:
            return {"answer": "I couldn't find anything on that in the 1911 "
                              "Britannica. Try different wording — 1911 "
                              "terminology can differ from today's.",
                    "sources": []}

        title, page, text = results[0]
        passages = best_passages(text, terms)
        answer = (f"According to the 1911 Britannica article “{title}”:\n\n"
                  + "\n\n".join(passages))

        sources = [{
            "title": t,
            "url": "https://en.wikisource.org/wiki/" +
                   urllib.parse.quote(p.replace(" ", "_")),
        } for t, p, _ in results]
        return {"answer": answer, "sources": sources}


class Handler(BaseHTTPRequestHandler):
    api = None

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/api/ask":
                q = urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
                resp = self.api.ask(q)
                self._send(200, json.dumps(resp).encode())
            elif parsed.path == "/api/stats":
                self._send(200, json.dumps({"articles": self.api.count}).encode())
            elif parsed.path in ("/", "/index.html"):
                with open(os.path.join(ROOT, "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            elif parsed.path == "/search.js":
                with open(os.path.join(ROOT, "search.js"), "rb") as f:
                    self._send(200, f.read(), "text/javascript; charset=utf-8")
            elif parsed.path.startswith("/data/") and ".." not in parsed.path:
                fp = os.path.join(ROOT, parsed.path.lstrip("/"))
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        self._send(200, f.read(), "application/octet-stream")
                else:
                    self._send(404, b'{"error":"not found"}')
            else:
                self._send(404, b'{"error":"not found"}')
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc()
            if parsed.path.startswith("/api/"):
                self._send(500, json.dumps(
                    {"error": f"{type(e).__name__}: {e}"}).encode())
            else:
                self._send(500, b'{"error":"internal error"}')

    def log_message(self, *a):
        pass


def main():
    Handler.api = Api()
    print(f"{Handler.api.count} articles loaded.")
    print(f"Serving on  http://localhost:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
