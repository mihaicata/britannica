/* Client-side RAG search over the static shards produced by build_static.py.
   Works in the browser (GitHub Pages) and in Node (for tests).            */
(function (global) {
  const STOP = new Set(("a an and are as at be by for from has have how i in is it its " +
    "of on or that the this to was were what when where which who whom why will with " +
    "you your me my we our did do does about tell say said explain describe give " +
    "please can could would should there their they them he she his her").split(" "));
  const QPREFIX = /^(who|what|when|where|why|how|which|whose|whom)\s+(is|are|was|were|did|does|do|has|have|had)\s+/i;
  const WS_BASE = "https://en.wikisource.org/wiki/1911_Encyclop%C3%A6dia_Britannica/";

  let loader = null;          // async (path) -> parsed JSON | null (404)
  let titles = null, per = 200, N = 0, titleMap = null;
  const idxCache = new Map(), contentCache = new Map();

  function tokens(q) {
    q = q.replace(QPREFIX, "");
    const words = q.toLowerCase().match(/[a-z0-9']+/g) || [];
    const t = words.filter(w => w.length > 1 && !STOP.has(w));
    return t.length ? t : words;
  }

  async function init(l) {
    loader = l;
    const t = await loader("data/titles.json.gz");
    if (!t) throw new Error("no-data");
    titles = t.titles; per = t.per; N = titles.length;
    titleMap = new Map();
    titles.forEach((title, i) => titleMap.set(title.toLowerCase(), i));
    return N;
  }

  async function postings(term) {
    const p = term.slice(0, 2).replace(/'/g, "_");
    if (!idxCache.has(p)) idxCache.set(p, (await loader("data/idx/" + p + ".json.gz")) || {});
    return idxCache.get(p)[term] || null;
  }

  async function getDoc(id) {
    const s = Math.floor(id / per);
    if (!contentCache.has(s)) {
      contentCache.set(s, await loader("data/content/" + s + ".json.gz"));
      if (contentCache.size > 8) contentCache.delete(contentCache.keys().next().value);
    }
    return contentCache.get(s)[id % per];   // [title, text]
  }

  function bestPassages(text, terms, maxPassages = 2, maxLen = 900) {
    let paras = text.split("\n\n").map(p => p.trim()).filter(p => p.length > 60);
    if (!paras.length) paras = [text.slice(0, maxLen)];
    const score = p => {
      const pl = p.toLowerCase();
      let h = 0; for (const t of new Set(terms)) if (pl.includes(t)) h++;
      return h;
    };
    const order = paras.map((p, i) => i).sort((a, b) => score(paras[b]) - score(paras[a]) || a - b);
    return order.slice(0, maxPassages).sort((a, b) => a - b).map(i => {
      let p = paras[i];
      if (p.length > maxLen) p = p.slice(0, maxLen).replace(/\s+\S*$/, "") + " …";
      return p;
    });
  }

  async function ask(q) {
    const terms = tokens(q);
    if (!terms.length)
      return { answer: "Ask me something — I hold the entire 1911 Encyclopædia Britannica.", sources: [] };

    const scores = new Map();
    for (const t of terms) {
      const pl = await postings(t);
      if (!pl) continue;
      const df = pl.length / 2, idf = Math.log(1 + N / df);
      for (let i = 0; i < pl.length; i += 2)
        scores.set(pl[i], (scores.get(pl[i]) || 0) + (1 + Math.log(pl[i + 1])) * idf);
    }
    const joined = terms.join(" ");
    const exact = titleMap.get(joined);
    if (exact !== undefined) scores.set(exact, (scores.get(exact) || 0) + 1e6);

    let cands = [...scores.entries()].sort((a, b) => b[1] - a[1]).slice(0, 80);
    for (const c of cands) {
      const tl = titles[c[0]].toLowerCase();
      let hits = 0; for (const t of terms) if (tl.includes(t)) hits++;
      c[1] *= 1 + 1.5 * hits / terms.length;
    }
    cands.sort((a, b) => b[1] - a[1]);
    cands = cands.slice(0, 4);

    if (!cands.length)
      return { answer: "I couldn't find anything on that in the 1911 Britannica. " +
                       "Try different wording — 1911 terminology can differ from today's.", sources: [] };

    const [title, text] = await getDoc(cands[0][0]);
    const answer = "According to the 1911 Britannica article “" + title + "”:\n\n" +
                   bestPassages(text, terms).join("\n\n");
    const sources = cands.map(c => ({
      title: titles[c[0]],
      url: WS_BASE + encodeURIComponent(titles[c[0]].replace(/ /g, "_")),
    }));
    return { answer, sources };
  }

  global.EBSearch = { init, ask, tokens };
})(typeof window !== "undefined" ? window : globalThis);

if (typeof module !== "undefined" && module.exports) module.exports = globalThis.EBSearch;
