"""Text aus Word, Excel, PowerPoint, OpenDocument, RTF, E-Mail und PDF – mit winzigen, selbst gebauten Dateien."""
import zipfile

import pytest

from flexano import dokumente as D

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
X = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def pack(p, files):
    with zipfile.ZipFile(p, "w") as z:
        for n, t in files.items():
            z.writestr(n, t)
    return p


def test_word(tmp_path):
    p = pack(tmp_path / "a.docx", {"word/document.xml": f"""<w:document {W}><w:body>
      <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Titel &amp; mehr</w:t></w:r></w:p>
      <w:p><w:r><w:t>Hallo </w:t></w:r><w:r><w:t>Welt</w:t><w:tab/><w:t>2</w:t></w:r></w:p>
      <w:p><w:pPr><w:numPr/></w:pPr><w:r><w:t>Punkt</w:t></w:r></w:p>
      <w:tbl><w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>"""})
    assert D.text_aus(p) == "# Titel & mehr\nHallo Welt\t2\n- Punkt\nA | B"


def test_excel_mit_datum_und_luecken(tmp_path):
    p = pack(tmp_path / "a.xlsx", {
        "xl/workbook.xml": f'<workbook {X}><sheets><sheet name="Kosten" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/sharedStrings.xml": f"<sst {X}><si><t>Name</t></si><si><r><t>Mül</t></r><r><t>ler</t></r></si></sst>",
        "xl/styles.xml": f'<styleSheet {X}><numFmts><numFmt numFmtId="164" formatCode="dd/mm/yyyy"/></numFmts><cellXfs><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": f"""<worksheet {X}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="b"><v>1</v></c></row>
            <row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2" s="1"><v>46380</v></c><c r="C2"><v>12.5</v></c></row></sheetData></worksheet>"""})
    assert D.text_aus(p) == "## Tabelle „Kosten“\nName |  | WAHR\nMüller | 2026-12-24 | 12.5"


def test_praesentation_reihenfolge(tmp_path):
    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    p = pack(tmp_path / "a.pptx", {f"ppt/slides/slide{i}.xml": f"<s {a}><a:p><a:r><a:t>Seite {i}</a:t></a:r></a:p></s>" for i in (10, 2, 1)})
    assert D.text_aus(p) == "## Folie 1\nSeite 1\n\n## Folie 2\nSeite 2\n\n## Folie 3\nSeite 10"


def test_opendocument(tmp_path):
    p = pack(tmp_path / "a.odt", {"content.xml": """<o:c xmlns:o="o" xmlns:t="t" xmlns:b="b"><o:body><o:text><t:h t:outline-level="2">Kopf</t:h>
      <t:p>eins<t:s t:c="2"/>zwei <t:span>drei</t:span>!</t:p><b:table b:name="T"><b:table-row><b:table-cell><t:p>1</t:p></b:table-cell>
      <b:table-cell b:number-columns-repeated="1000"/></b:table-row></b:table></o:text></o:body></o:c>"""})
    assert D.text_aus(p) == "## Kopf\neins  zwei drei!\n\n## Tabelle „T“\n1"


def test_rtf_und_mail(tmp_path):
    r = tmp_path / "a.rtf"
    r.write_bytes(rb"{\rtf1\ansi\ansicpg1252{\fonttbl{\f0 Arial;}}{\*\generator X;}Gr\'f6\'dfe \u8364?\par {\b fett} \{x\}\tab y}")
    assert D.text_aus(r) == "Größe €\nfett {x}\ty"
    m = tmp_path / "a.eml"
    m.write_bytes("From: Eva <eva@x.de>\nSubject: =?utf-8?q?Gr=C3=BC=C3=9Fe?=\nContent-Type: text/html; charset=utf-8\n\n<p>Hallo <b>Fabian</b></p>".encode())
    assert D.text_aus(m) == "Von: Eva <eva@x.de>\nBetreff: Grüße\n\nHallo Fabian"


def test_kaputt_und_gefaehrlich(tmp_path):
    p = tmp_path / "a.docx"
    p.write_text("kein Zip")
    with pytest.raises(D.Unlesbar, match="beschädigt"):
        D.text_aus(p)
    pack(p, {"word/document.xml": '<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'})
    with pytest.raises(D.Unlesbar, match="unerlaubte"):
        D.text_aus(p)
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:  # Zip-Bombe
        z.writestr("word/document.xml", b" " * (D.MAX_UNPACKED + 1))
    with pytest.raises(D.Unlesbar, match="zu groß"):
        D.text_aus(p)


def test_klartext_kodierungen():
    assert D.klartext("Größe".encode()) == D.klartext("Größe".encode("cp1252")) == D.klartext("Größe".encode("utf-16")) == D.klartext(b"\xef\xbb\xbf" + "Größe".encode()) == "Größe"


def test_pdf(tmp_path):
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(200, 200)
    w.write(tmp_path / "leer.pdf")
    assert D.text_aus(tmp_path / "leer.pdf") == ""
    w.encrypt("geheim")
    w.write(tmp_path / "zu.pdf")
    with pytest.raises(D.Unlesbar, match="Passwort"):
        D.text_aus(tmp_path / "zu.pdf")
    (tmp_path / "kaputt.pdf").write_bytes(b"%PDF-1.4 nichts")
    with pytest.raises(D.Unlesbar, match="beschädigt"):
        D.text_aus(tmp_path / "kaputt.pdf")
