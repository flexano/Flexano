from flexano.webtext import decode, html_to_text, lesen


def test_menue_weg_inhalt_bleibt():
    r = lesen("""<html><head><title> Mein  Laden </title><meta name="description" content="Alles da"></head><body>
      <header><a href="/start">Start</a></header><nav><ul><li>Menü 1</li></ul></nav>
      <main><h1>Öffnungszeiten</h1><p>Mo&ndash;Fr <b>9</b> bis&nbsp;18&nbsp;Uhr</p><ul><li>Laden<li>Café</ul>
      <table><tr><th>Tag</th><th>Zeit</th></tr><tr><td>Sa</td><td>10–14</td></tr></table>
      <p>Mehr im <a href="kontakt.html#x">Kontakt</a>.</p></main><footer>Impressum</footer></body></html>""", "https://laden.de/a/")
    assert r["title"] == "Mein Laden" and r["description"] == "Alles da"
    assert "## Öffnungszeiten" in r["text"] and "Mo–Fr 9 bis 18 Uhr" in r["text"] and "- Laden\n- Café" in r["text"]
    assert "Tag | Zeit\n" in r["text"] and "Sa | 10–14" in r["text"]
    assert "Menü" not in r["text"] and "Impressum" not in r["text"]
    assert r["links"] == [("Kontakt", "https://laden.de/a/kontakt.html#x"), ("Start", "https://laden.de/start")]


def test_kaputte_seiten_verschlucken_nichts():
    assert "Wichtig" in html_to_text("<nav><a>x</a><p>Wichtig</p>" + "<p>Text</p>" * 60)[1]          # <nav> nie geschlossen
    assert "Danach" in html_to_text("<svg/><p>Danach</p>")[1]
    t, x = html_to_text("<title>Seite</title><svg><title>Pfeil</title><path/></svg><p>Hallo</p>")
    assert t == "Seite" and x == "Hallo"                                                              # Titel eines Bildes gehört nicht zur Seite
    assert html_to_text("<script>if (a < b) { x = '<p>'; }</script>da")[1] == "da"
    assert html_to_text("") == ("", "") and html_to_text("<p>1 < 2 & 3 > 2</p>")[1] == "1 < 2 & 3 > 2"


def test_kopf_eines_artikels_zaehlt():
    assert "Titelzeile" in html_to_text("<article><header><h1>Titelzeile</h1></header><p>Text</p></article>")[1]


def test_code_behaelt_einrueckung():
    assert "def f():\n    return 1" in html_to_text("<pre>def f():\n    return 1</pre>")[1]


def test_zeichensatz():
    assert decode("Größe".encode("latin-1"), "text/html; charset=ISO-8859-1") == "Größe"
    assert decode(b'<meta charset="iso-8859-1">Gr\xf6\xdfe').endswith("Größe")
    assert decode("Größe".encode()) == "Größe" and decode("Größe".encode("cp1252")) == "Größe"
    assert decode(b"\xef\xbb\xbfab") == "ab" and decode("ä".encode("utf-16")) == "ä" and decode(b"a", "text/html; charset=quatsch") == "a"
