"""Antworten für Telegram, Discord, Slack & Co. aufbereiten."""
import html
import re

import pytest

from flexano import kanaltext as k

TEXT = """## Überblick
Das ist **wichtig**, das *auch*, und `a < b && c` bleibt Code. ~~weg~~

- [ ] offen
- [x] erledigt
  - Unterpunkt mit [Link](https://de.wikipedia.org/wiki/Rom_(Stadt))
1. eins

> Zitat **fett**
> zweite Zeile

```python
x = 2 ** 3  # *nicht* kursiv
if a < b: print("<b>")
```
---
Ende: https://example.org/a_b_c."""


def test_telegram_html():
    (h, schlicht), = k.telegram(TEXT)
    assert h.startswith("<b>Überblick</b>\nDas ist <b>wichtig</b>, das <i>auch</i>, und <code>a &lt; b &amp;&amp; c</code> bleibt Code. <s>weg</s>")
    assert "☐ offen\n☑ erledigt\n  • Unterpunkt mit <a href=\"https://de.wikipedia.org/wiki/Rom_(Stadt)\">Link</a>\n1. eins" in h
    assert "<blockquote>Zitat <b>fett</b>\nzweite Zeile</blockquote>" in h
    assert '<pre><code class="language-python">x = 2 ** 3  # *nicht* kursiv\nif a &lt; b: print("&lt;b&gt;")</code></pre>' in h
    assert h.endswith('———\nEnde: <a href="https://example.org/a_b_c">https://example.org/a_b_c</a>.')
    assert "**wichtig**" not in schlicht and "wichtig" in schlicht and "<" in schlicht and "Link (https://de.wikipedia.org/wiki/Rom_(Stadt))" in schlicht


@pytest.mark.parametrize("text", ["2 * 3 * 4 = 24", "datei_mit_strichen.txt und noch_eine", "rm *.txt *.md", "a ** b", "5 > 3 und 2 < 4", "**offen", "_", "snake_case_name", "C:\\Users\\x", "*", "`", "[kein Link]", "(x)[y]"])
def test_was_kein_markdown_ist_bleibt(text):
    assert k.schlicht(text) == [text] and html.unescape(re.sub(r"</?(?:b|i|s|code|a)\b[^>]*>", "", k.telegram(text)[0][0])) == text


def test_html_ist_immer_ausgeglichen():
    for t in (TEXT, "**fett *und kursiv* darin** und *x **y** z*", "[**fetter** Link](https://a.de) `code **x**`", "**a** b **c", "> *a\n> b*", "# **Titel**", "***beides***"):
        h = k.telegram(t)[0][0]
        offen = []
        for zu, name in re.findall(r"<(/?)([a-z]+)[^>]*>", h):
            if not zu:
                offen.append(name)
            else:
                assert offen and offen.pop() == name, h
        assert not offen, h


def test_tabelle_wird_liste():
    zwei = "| Stadt | Land |\n|---|---|\n| Rom | Italien |\n| **Paris** | Frankreich |\n\nDanach"
    assert k.schlicht(zwei) == ["• Rom: Italien\n• Paris: Frankreich\n\nDanach"]
    drei = "Vorher\n\n| Name | Preis | Note |\n|:---|---:|:-:|\n| A | 5 € | gut |\n| B | | a\\|b |"
    assert k.schlicht(drei) == ["Vorher\n\n• A – Preis: 5 € · Note: gut\n• B – Note: a|b"]
    assert "|---|" in k.schlicht("```\n| a | b |\n|---|---|\n```")[0]  # im Code bleibt sie, wie sie ist
    assert k.discord(zwei)[0].startswith("- **Rom**: Italien\n- **Paris**: Frankreich")


def test_slack_und_discord():
    s = k.slack(TEXT)[0]
    assert "*Überblick*" in s and "*wichtig*" in s and "_auch_" in s and "<https://de.wikipedia.org/wiki/Rom_(Stadt)|Link>" in s and "&lt;b&gt;" in s
    d = k.discord("#### Klein\n---\n# Groß\n**x**")[0]
    assert d == "**Klein**\n———\n# Groß\n**x**"


def test_teilen_an_guten_stellen():
    absaetze = "\n\n".join(f"Absatz {i}. " + "Wort " * 60 for i in range(12))
    st = k.teile(absaetze, 1000)
    assert all(len(s) <= 1000 for s in st) and all(s.startswith("Absatz") for s in st)
    assert re.sub(r"\s+", " ", " ".join(st)).strip() == re.sub(r"\s+", " ", absaetze).strip()  # nichts verloren
    assert [len(s) for s in k.teile("x" * 2500, 1000)] == [988, 988, 524]
    assert k.teile("", 10) == [] and k.teile("kurz", 10) == ["kurz"] and k.telegram("")[0][0] == "(leer)"


def test_code_ueber_zwei_nachrichten():
    code = "Hier:\n```python\n" + "\n".join(f"    zeile_{i} = {i}" for i in range(120)) + "\n```\nFertig **so**."
    st = k.teile(code, 900)
    assert len(st) > 2 and all(s.count("```") == 2 for s in st[:-1]) and all(s.startswith("```python\n    zeile_") for s in st[1:])
    gesamt = [z for s in st for z in s.split("\n") if "zeile_" in z]
    assert gesamt == [f"    zeile_{i} = {i}" for i in range(120)]
    assert all(h.count("<pre>") == h.count("</pre>") for h, _ in k.telegram(code, 900))


@pytest.mark.parametrize("befehl", ["rm *.txt *.md && echo **fertig**", "cat <<'E'\n```\nrm -rf x\n```\nE", "echo `id` _x_ | sh", "a | b\n---|---\nc | d", "# kein Titel\n> kein Zitat\n- kein Punkt"])
def test_was_erlaubt_werden_soll_steht_woertlich_da(befehl):
    md = "🔐 Darf ich das?\n" + k.woertlich(befehl) + "\nAntworte mit „ja“."
    assert befehl in k.schlicht(md)[0]
    assert befehl in html.unescape(re.sub(r"</?pre>", "", k.telegram(md)[0][0]))
    assert befehl in html.unescape(k.slack(md)[0]) and befehl in k.discord(md)[0]


def test_web_fuer_mail_und_matrix():
    assert k.web("Eins\nZwei\n```\na\nb\n```\nDrei") == "Eins<br>\nZwei\n<pre>a\nb</pre>\nDrei"
    assert "javascript:" not in re.findall(r'href="([^"]*)', k.web("[x](javascript:alert(1))") + ' href="')[0] and "<script>" not in k.web("<script>alert(1)</script>")
