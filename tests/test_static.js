#!/usr/bin/env node
/* Test the client-side (GitHub Pages) search engine against shards built by
   build_static.py.  Usage: node tests/test_static.js <data-dir-parent>      */
const fs = require("fs");
const path = require("path");
const zlib = require("zlib");

const base = process.argv[2] || ".";
const EBSearch = require(path.join(__dirname, "..", "search.js"));

async function loader(rel) {
  const fp = path.join(base, rel);
  if (!fs.existsSync(fp)) return null;
  return JSON.parse(zlib.gunzipSync(fs.readFileSync(fp)).toString("utf-8"));
}

(async () => {
  const n = await EBSearch.init(loader);
  console.log(`static index: ${n} articles`);
  const cases = [
    ["What is an abacus?", "Abacus"],
    ["Who was Charlemagne?", "Charlemagne"],
    ["Tell me about the island of Zanzibar", "Zanzibar"],
    ["instrument for calculating with beads", "Abacus"],
    ["cloves and ivory east africa trade", "Zanzibar"],
  ];
  let failed = 0;
  for (const [q, expect] of cases) {
    const r = await EBSearch.ask(q);
    const top = r.sources.length ? r.sources[0].title : null;
    const ok = top === expect;
    if (!ok) failed++;
    console.log(`${ok ? "OK  " : "FAIL"} ${q.padEnd(45)} -> ${top}`);
  }
  const none = await EBSearch.ask("quantum mechanics wavefunction");
  console.log("no-result handling:", none.answer.slice(0, 50) + "…");
  if (failed) { console.error(`${failed} case(s) failed`); process.exit(1); }
  console.log("All static-mode tests passed.");
})();
