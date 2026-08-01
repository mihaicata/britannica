#!/usr/bin/env python3
"""Export britannica.db into static, GitHub-Pages-servable search shards.

Run after ingest.py:   python3 build_static.py
Output (commit it):    data/titles.json.gz
                       data/content/<n>.json.gz   (article texts, 200/shard)
                       data/idx/<xx>.json.gz      (inverted index by term prefix)

The browser then performs the whole RAG search client-side (see search.js) —
no backend needed, which is what GitHub Pages requires.
"""
import gzip
import json
import os
import re
import sqlite3
import sys
from collections import Counter

DB_PATH = "britannica.db"
OUT = "data"
PER_SHARD = 200          # articles per content shard
DF_CAP = 4000            # keep at most this many postings per term (top-tf)
TITLE_TF_BOOST = 4       # title words count this many extra times

STOPWORDS = set("""a an and are as at be by for from has have how i in is it its
of on or that the this to was were what when where which who whom why will with
you your me my we our did do does about tell say said explain describe give
please can could would should there their they them he she his her""".split())

TOKEN_RE = re.compile(r"[a-z0-9']+")

def tokens(text):
    return [w for w in TOKEN_RE.findall(text.lower())
            if len(w) > 1 and w not in STOPWORDS]

def gzwrite(path, obj):
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))

def prefix_of(term):
    return term[:2].replace("'", "_")


def main():
    if not os.path.exists(DB_PATH):
        sys.exit("britannica.db not found - run `python3 ingest.py` first.")
    os.makedirs(os.path.join(OUT, "content"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "idx"), exist_ok=True)

    db = sqlite3.connect(DB_PATH)
    n_total = db.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    print(f"Exporting {n_total} articles...")

    # temp postings store (keeps memory flat for the full 40k-article corpus)
    tmp_path = os.path.join(OUT, "_postings.tmp")
    if os.path.exists(tmp_path):
        os.remove(tmp_path)
    tmp = sqlite3.connect(tmp_path)
    tmp.execute("PRAGMA journal_mode=OFF")
    tmp.execute("CREATE TABLE post(term TEXT, doc INT, tf INT)")

    titles, shard_buf, shard_no = [], [], 0
    for title, text in db.execute("SELECT title, text FROM articles ORDER BY id"):
        docid = len(titles)
        titles.append(title)
        shard_buf.append([title, text])
        if len(shard_buf) == PER_SHARD:
            gzwrite(os.path.join(OUT, "content", f"{shard_no}.json.gz"), shard_buf)
            shard_buf, shard_no = [], shard_no + 1

        tf = Counter(tokens(text))
        for w in tokens(title):
            tf[w] += TITLE_TF_BOOST
        tmp.executemany("INSERT INTO post VALUES (?,?,?)",
                        [(t, docid, c) for t, c in tf.items()])
        if docid % 1000 == 0:
            tmp.commit()
            print(f"  tokenized {docid}/{n_total}", end="\r")
    if shard_buf:
        gzwrite(os.path.join(OUT, "content", f"{shard_no}.json.gz"), shard_buf)
    tmp.commit()
    gzwrite(os.path.join(OUT, "titles.json.gz"),
            {"titles": titles, "per": PER_SHARD})
    print(f"\n  content: {shard_no + 1} shards")

    # group postings by term, bucket by 2-char prefix, one gz file per prefix
    print("Building inverted index (this sorts all postings; a few minutes)...")
    cur_prefix, bucket, cur_term, plist = None, {}, None, []
    n_terms = 0

    def flush_term():
        nonlocal plist, n_terms
        if cur_term is None:
            return
        if len(plist) // 2 > DF_CAP:            # cap very common terms by tf
            pairs = sorted(
                (plist[i:i + 2] for i in range(0, len(plist), 2)),
                key=lambda p: -p[1])[:DF_CAP]
            pairs.sort(key=lambda p: p[0])
            flat = [x for p in pairs for x in p]
        else:
            flat = plist
        bucket[cur_term] = flat
        n_terms += 1
        plist = []

    def flush_bucket():
        if cur_prefix is not None and bucket:
            gzwrite(os.path.join(OUT, "idx", f"{cur_prefix}.json.gz"), bucket)

    for term, doc, tf in tmp.execute(
            "SELECT term, doc, tf FROM post ORDER BY term, doc"):
        if term != cur_term:
            flush_term()
            p = prefix_of(term)
            if p != cur_prefix:
                flush_bucket()
                bucket, cur_prefix = {}, p
            cur_term = term
        plist += [doc, tf]
    flush_term()
    flush_bucket()

    tmp.close()
    os.remove(tmp_path)

    size = sum(os.path.getsize(os.path.join(dp, f))
               for dp, _, fs in os.walk(OUT) for f in fs)
    print(f"Done. {n_terms} terms indexed; data/ is {size/1e6:.0f} MB.")
    print("Commit the data/ folder and push - GitHub Pages will serve it.")


if __name__ == "__main__":
    main()
