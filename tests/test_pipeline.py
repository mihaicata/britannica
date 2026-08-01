#!/usr/bin/env python3
"""Offline end-to-end test: clean realistic EB1911 wikitext fixtures, build the
FTS index, and run retrieval queries through the app's Api class.
Run: python3 tests/test_pipeline.py
"""
import os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ingest

FIXTURES = {
    "1911 Encyclopædia Britannica/Abacus": """{{EB1911 header
 | previous = Abaco
 | next = Abaddon
 | wikipedia = Abacus
}}
'''ABACUS''' (Gr. {{polytonic|ἄβαξ}}, a slab; Fr. ''abaque'', ''tailloir''), in
[[architecture]], the upper member of the [[capital]] of a column. Its chief
function is to provide a larger supporting surface for the architrave or arch
it has to carry.<ref>See {{sc|Vitruvius}}, ''De architectura''.</ref>

The name of abacus is also given, in [[arithmetic]], to an instrument for
calculating, consisting of beads or counters strung on wires within a frame.
It was used by the [[Ancient Greece|Greeks]] and [[Rome|Romans]], and is still
employed in [[China]], [[Japan]] and [[Russia]] for the purposes of computation.

{{EB1911 fine print|In Roman practice the abacus was a table strewn with sand,
on which figures were traced.}}
[[Category:EB1911:Architecture]]""",

    "1911 Encyclopædia Britannica/Charlemagne": """{{EB1911 header}}
'''CHARLEMAGNE''' (742–814), or {{sc|Charles the Great}}, Roman emperor, and
king of the [[Franks]], was the elder son of [[Pippin the Short|Pippin]], king
of the Franks. He became sole ruler in 771, conquered the kingdom of the
[[Lombards]], subdued the [[Saxons]], and on Christmas Day 800 was crowned
emperor of the Romans by [[Pope Leo III]] at [[Rome]].

== Reign ==
His reign was marked by a revival of learning known as the Carolingian
renaissance. He died at [[Aachen|Aix-la-Chapelle]] on the 28th of January 814,
and was buried there.""",

    "1911 Encyclopædia Britannica/Zanzibar": """{{EB1911 header}}
'''ZANZIBAR''', an island off the east coast of [[Africa]], forming with
[[Pemba]] and adjacent islets a British protectorate. The town of Zanzibar is
the chief centre of the trade of East Africa, exporting cloves and ivory.""",
}


def main():
    tmp = tempfile.mkdtemp()
    dbpath = os.path.join(tmp, "britannica.db")
    db = ingest.open_db(dbpath)
    for page, wt in FIXTURES.items():
        text = ingest.clean_wikitext(wt)
        assert "{{" not in text and "[[" not in text and "<ref" not in text, text
        db.execute("INSERT INTO articles(title,page,text) VALUES (?,?,?)",
                   (ingest.headword(page), page, text))
    db.commit()

    abacus = db.execute("SELECT text FROM articles WHERE title='Abacus'").fetchone()[0]
    assert "upper member of the capital" in abacus
    assert "Vitruvius" not in abacus            # ref stripped
    assert "Greeks" in abacus and "Romans" in abacus   # link display kept
    assert "Roman practice" in abacus           # fine-print template content kept
    assert "Category" not in abacus
    print("clean_wikitext: OK")

    # point the app at the fixture DB and query it
    import app
    app.DB_PATH = dbpath
    api = app.Api()
    for q, expect in [
        ("What is an abacus?", "Abacus"),
        ("Who was Charlemagne?", "Charlemagne"),
        ("Tell me about the island of Zanzibar", "Zanzibar"),
        ("instrument for calculating with beads", "Abacus"),
    ]:
        r = api.ask(q)
        top = r["sources"][0]["title"] if r["sources"] else None
        status = "OK " if top == expect else "FAIL"
        print(f"{status} {q!r:45} -> {top}")
        assert top == expect, r
    r = api.ask("quantum mechanics wavefunction")
    print("no-result handling:", r["answer"][:60], "…")

    # static export (GitHub Pages mode)
    import subprocess, shutil
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cwd = os.getcwd()
    os.chdir(tmp)
    try:
        shutil.copy(os.path.join(root, "build_static.py"), tmp)
        subprocess.run([sys.executable, "build_static.py"], check=True)
        node = shutil.which("node")
        if node:
            subprocess.run([node, os.path.join(root, "tests", "test_static.js"),
                            tmp], check=True)
        else:
            print("node not found - skipped static-mode JS test")
    finally:
        os.chdir(cwd)

    print("\nAll tests passed.")


if __name__ == "__main__":
    main()
