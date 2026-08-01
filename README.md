# Enciclopedia — converse with the 1911 Encyclopædia Britannica

A fully local web app: the complete **Encyclopædia Britannica, Eleventh Edition
(1911)** — ~40,000 public-domain articles — in a searchable RAG index you can
query by **text or voice**.

- **Retrieval-only RAG**: BM25 full-text search (SQLite FTS5) + best-passage
  extraction. No LLM, no API keys, no cloud — everything runs on your machine.
- **Voice in / voice out** via the browser's Web Speech API (Chrome, Edge, Safari).
- **Zero dependencies**: Python 3.8+ standard library only.

> Why 1911? The modern Britannica is copyrighted. The celebrated 11th edition
> is public domain, and its proofread transcription is maintained by the
> [Wikisource community](https://en.wikisource.org/wiki/1911_Encyclop%C3%A6dia_Britannica).

## Quick start (local)

```bash
# 1. Download & index the entire encyclopedia (one-time, ~30-60 min, resumable)
python3 ingest.py

# 2. Run the app
python3 app.py

# 3. Open http://localhost:8011
```

Want to try it before the full download? `python3 ingest.py --limit 300`
ingests the first 300 articles in about a minute (re-run without `--limit`
later; it resumes where it left off).

## Deploying on GitHub Pages

GitHub Pages is static hosting — no Python backend runs there. The app
supports this: it detects the missing backend and searches entirely
**in the browser**, using pre-built compressed index shards. Build and
commit them once:

```bash
python3 ingest.py          # if you haven't already
python3 build_static.py    # exports the data/ folder (~150-250 MB, sharded)
git add data
git commit -m "add static search index"
git push
```

In the repo settings, enable Pages for the main branch, root folder.
Opening the page then loads only the shards each query needs (a few hundred
KB per question), decompressed client-side — the full encyclopedia is never
downloaded at once.

## How it works

```
ingest.py        Wikisource API → wikitext cleaner → britannica.db (SQLite FTS5)
app.py           local mode: /api/ask → BM25 (title-boosted) → best-paragraph
                 extraction → answer + source links
build_static.py  Pages mode: exports data/ (titles, content shards,
                 prefix-sharded inverted index, all .json.gz)
search.js        in-browser tf-idf search + passage extraction (Pages mode)
index.html       chat UI · 🎤 SpeechRecognition · 🔊 speechSynthesis ·
                 auto-detects server vs static mode
```

The local index is ~300-400 MB on disk. Re-running `ingest.py` skips
articles already downloaded, so it's safe to interrupt.

## Notes

- The 1911 edition reflects the knowledge — and the biases — of its era.
  Nothing after 1911 exists in it.
- Article text © none (public domain); transcription courtesy of Wikisource.
- `britannica.db` is not committed to the repo (see `.gitignore`); build it
  locally with `ingest.py`. The `data/` folder (static shards) IS meant to
  be committed if you deploy on GitHub Pages.
