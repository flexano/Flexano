"""Formatierter Text im Dashboard (web/js/05-text.js): Markdown → HTML. Läuft mit Node, wenn es da ist."""
import json
import shutil
import subprocess

import pytest

from flexano.oberflaeche import WEB

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node ist nicht da")

VORSPANN = r"""
const t = (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => v?.[k] ?? ""), ic = (n) => `[${n}]`;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const js = (v) => esc(JSON.stringify(String(v ?? "")));
"""


def md(*texte):
    skript = VORSPANN + (WEB / "js" / "05-text.js").read_text("utf-8") + f"\nconsole.log(JSON.stringify({json.dumps(texte)}.map(md)));"
    r = subprocess.run(["node", "-"], input=skript, capture_output=True, text=True, timeout=30, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-1500:]
    aus = json.loads(r.stdout)
    return aus if len(texte) > 1 else aus[0]


@pytest.mark.parametrize("text, html", [
    ("Hallo **du**, das ist *gut* und ~~alt~~.", "<p>Hallo <b>du</b>, das ist <i>gut</i> und <s>alt</s>.</p>"),
    ("eins\nzwei\n\ndrei", "<p>eins<br>zwei</p><p>drei</p>"),
    ("# Groß\n### Klein", "<h3>Groß</h3><h4>Klein</h4>"),
    ("`a **b** c` und __fett__ und _kursiv_", "<p><code>a **b** c</code> und <b>fett</b> und <i>kursiv</i></p>"),
    ("datei_mit_strichen.py und 2 * 3 * 4", "<p>datei_mit_strichen.py und 2 * 3 * 4</p>"),
    (r"\*kein\* Kursiv", "<p>*kein* Kursiv</p>"),
    ("***beides***", "<p><b><i>beides</i></b></p>"),
    ("oben\n\n---\n\nunten", "<p>oben</p><hr><p>unten</p>"),
    ("> Zitat\n> weiter\n\nText", "<blockquote><p>Zitat<br>weiter</p></blockquote><p>Text</p>"),
    ("", ""),
])
def test_grundlagen(text, html):
    assert md(text) == html


@pytest.mark.parametrize("text, html", [
    ("- a\n- b", "<ul><li>a</li><li>b</li></ul>"),
    ("- a\n  - a1\n  - a2\n- b", "<ul><li>a<ul><li>a1</li><li>a2</li></ul></li><li>b</li></ul>"),
    ("1. eins\n\n2. zwei\n\n3. drei", "<ol><li>eins</li><li>zwei</li><li>drei</li></ol>"),
    ("1. eins\n   - unter\n2. zwei", "<ol><li>eins<ul><li>unter</li></ul></li><li>zwei</li></ol>"),
    ("1. eins\n\nDazwischen\n\n2. zwei", '<ol><li>eins</li></ol><p>Dazwischen</p><ol start="2"><li>zwei</li></ol>'),
    ("- [ ] offen\n- [x] fertig", '<ul><li class="mdk"><input type="checkbox" disabled> offen</li><li class="mdk"><input type="checkbox" disabled checked> fertig</li></ul>'),
    ("Text:\n- a\nDanach", "<p>Text:</p><ul><li>a</li></ul><p>Danach</p>"),
    ("- a\n1. b", "<ul><li>a</li></ul><ol><li>b</li></ol>"),
])
def test_listen(text, html):
    assert md(text) == html


def test_code_im_listenpunkt_und_ohne_ende():
    a, b, c, leer = md("1. Tippe:\n   ```bash\n   ls -l\n     tief\n   ```\n2. Fertig", "Schau:\n```python\nx = 1\n**y**", "~~~\n```\n~~~", "```\n```\nText")
    assert "<li>Tippe:<div class=\"codeb\">" in a and "<pre><code>ls -l\n  tief</code></pre></div></li><li>Fertig</li></ol>" in a and "<span>bash</span>" in a
    assert b.endswith("<pre><code>x = 1\n**y**</code></pre></div>"), "Flexano schreibt noch: Das Halbe ist schon Code"
    assert "<code>```</code>" in c and "<code></code>" in leer and leer.endswith("<p>Text</p>")


def test_tabellen():
    a, b, c = md("| Name | Preis |\n|:--|--:|\n| A `x|y` | **5** |\n\nDanach", "|a|b|\n|c|d|", "Name | Wert\n--- | ---\na | b\\|c")
    assert "<thead><tr><th>Name</th><th style=\"text-align:right\">Preis</th></tr></thead>" in a and '<td style="text-align:right"><b>5</b></td>' in a and a.endswith("<p>Danach</p>")
    assert "<thead>" not in b and b.count("<tr>") == 2 and "<td>b|c</td>" in c and "---" not in c


def test_links():
    a, b, c, d, e, f = md("[Seite](https://de.wikipedia.org/wiki/Mars_(Planet)) da", "Siehe https://x.de/a_b_c. Oder (https://y.de)!", '„https://z.de“ und "https://q.de/?a=1&b=2"',
                          "[Bericht](/home/ich/Mein%20Bericht.pdf)", "[klick](javascript:alert(1))", "**https://fett.de**")
    assert '<a href="https://de.wikipedia.org/wiki/Mars_(Planet)" target="_blank" rel="noopener">Seite</a> da' in a
    assert '<a href="https://x.de/a_b_c" target="_blank" rel="noopener">https://x.de/a_b_c</a>. Oder (<a href="https://y.de"' in b and "</a>)!" in b
    assert 'href="https://z.de"' in c and 'href="https://q.de/?a=1&amp;b=2"' in c
    assert "showOpen(&quot;/home/ich/Mein%20Bericht.pdf&quot;)" in d and "<a" not in e and '<b><a href="https://fett.de"' in f


def test_fremdes_wird_nie_zu_html():
    for s in md('<img src=x onerror=alert(1)>', '[a](https://x.de/"onmouseover="alert(1))', '![" onerror="alert(1)](/api/x)', "`<script>`", "```\n</code><script>\n```", '![a](https://x.de/a.png"onerror="alert(1))',
                "[a](/home/x');alert(1)//)", "| <b onclick=x> |\n|--|\n| y |", "\x01" + "0\x01 Trick"):
        ohne_text = s.replace("&lt;", "").replace("&quot;", "").replace("&#39;", "")
        assert "<script" not in ohne_text and "<img src=x" not in s and ' onerror="' not in s and ' onmouseover="' not in s and "<b onclick" not in s, s


def test_bilder():
    eigen, fremd, datei, rest = md("![Fuchs](/api/file?path=x)", "![Karte](https://boese.example/x.png?wort=geheim)", "![](/home/ich/Bild 1.png)\n![b](/home/ich/b&c.png)", "![nichts](ftp://x)")
    assert eigen == '<p><img src="/api/file?path=x" alt="Fuchs"></p>'
    assert "<img" not in fremd and "boese.example" in fremd and "mdBildLaden(this)" in fremd, "aus dem Internet lädt erst nach einem Klick"
    assert "path=%2Fhome%2Fich%2Fb%26c.png" in datei and "<img" not in rest
