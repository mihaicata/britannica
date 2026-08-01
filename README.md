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

## Quick start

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

## How it works

```
ingest.py   Wikisource API → wikitext cleaner → britannica.db (SQLite FTS5)
app.py      /api/ask?q=… → BM25 search (title-boosted) → best-paragraph
            extraction → answer + source links
static/     chat UI · 🎤 SpeechRecognition · 🔊 speechSynthesis
```

The index is ~300-400 MB on disk. Re-running `ingest.py` skips articles
already downloaded, so it's safe to interrupt.

## Notes

- The 1911 edition reflects the knowledge — and the biases — of its era.
  Nothing after 1911 exists in it.
- Article text © none (public domain); transcription courtesy of Wikisource.
- `britannica.db` is not committed to the repo (see `.gitignore`); build it
  locally with `ingest.py`.
