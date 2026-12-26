"""Rechner: exakt, deutsche Schreibweise, keine Endlosrechnung."""
import time

import pytest

from flexano.rechner import mehrzeilig


@pytest.mark.parametrize("text,soll", [
    ("17*23+sqrt(2)", "392.414213562373"), ("0.1+0.2", "0.3"), ("0,1 + 0,2", "0.3"), ("1.234,56 + 1", "1235.56"),
    ("1.000.000*2", "2000000"), ("1,234.56*2", "2469.12"), ("1 000 000 / 4", "250000"), ("1'000,50 + 1", "1001.5"),
    ("1.234*2", "2.468"),  # ein einzelner Punkt ist ein Dezimalpunkt
    ("log(8,2)", "3"), ("log(8, 2)", "3"), ("log10(1000)", "3"), ("ln(e)", "1"), ("sqrt(2,25)", "1.5"), ("max(1,5; 2,5)", "2.5"), ("max(1,5)", "5"),
    ("19% von 250", "47.5"), ("250 + 19%", "297.5"), ("250 - 10 %", "225"), ("19%", "0.19"), ("17 % 5", "2"), ("50% * 80", "40"), ("100 / 5%", "2000"),
    ("1/10**12", "0.000000000001"), ("2^10", "1024"), ("2**3**2", "512"), ("-2**2", "-4"), ("(-2)**2", "4"), ("2^-2", "0.25"),
    ("5!", "120"), ("3²+4²", "25"), ("√16", "4"), ("Wurzel aus 16", "4"), ("2(3+4)", "14"), ("2 pi", "6.28318530717959"), ("sin(30°)", "0.5"),
    ("gcd(12,18)", "6"), ("ggT(12; 18)", "6"), ("kgv(4,6)", "12"), ("comb(49,6)", "13983816"), ("1/3", "0.333333333333333"), ("10 : 4", "2.5"),
    ("100 geteilt durch 8", "12.5"), ("12 mal 3 plus 4", "40"), ("12 € * 3", "36"), ("5 + 3 =", "8"), ("5+3=?", "8"), ("round(2,5; 0)", "3"), ("round(2.675, 2)", "2.68"),
    ("7//2", "3"), ("0x1F + 1", "32"), ("1e3*2", "2000"), ("8**(1/3)", "2"), ("abs(-3,5)", "3.5"), ("mittelwert(1, 2, 6)", "3"),
    ("1234567890123/7", "176366841446.143"), ("99999999999999999999*9", "899999999999999999991"), (".5+.5", "1"),
])
def test_richtig(text, soll):
    assert mehrzeilig(text) == soll


def test_mehrere_zeilen_mit_namen():
    assert mehrzeilig("Miete = 850\nStrom = 75,50  # im Monat\nSumme = Miete + Strom\nSumme*12") == \
        "Miete = 850\nStrom = 75.5\nSumme = 925.5\nSumme*12 = 11106"


@pytest.mark.parametrize("text", ["9**9**9", "9**9**9**9", "factorial(100000)", "10**100000", "(10**5000)**5000", "((((2**9999)**9999)**9999))",
                                  "comb(10**9, 10**8)", "1e999999", "2**(10**20)", "exp(100000)", "(" * 3000, "-" * 3000 + "1", "round(1, 10**9)"])
def test_haengt_nie(text):
    t = time.time()
    assert "konnte nicht rechnen" in mehrzeilig(text)
    assert time.time() - t < 1


@pytest.mark.parametrize("text,warum", [("1/0", "durch 0"), ("5 %  0", "durch 0"), ("sqrt(-1)", "negativen"), ("(-8)**0.5", "reelle"), ("5 +", "fehlt eine Zahl"),
                                        ("(3+4", "„)“ fehlt"), ("foo(3)", "kenne ich nicht"), ("__import__('os')", "kenne ich nicht"), ("2 3", "verstehe ich nicht"),
                                        ("sin(1,2,3)", "verstehe"), ("log()", "fehlt eine Zahl"), ("pow(2)", "fehlt eine Angabe"), ("log(0)", "über 0")])
def test_klare_meldung(text, warum):
    out = mehrzeilig(text)
    assert "konnte nicht rechnen" in out and warum in out or warum == "verstehe" and "konnte nicht" in out, out


def test_riesige_zahl_wird_lesbar():
    out = mehrzeilig("3**20000")
    assert out.startswith("≈ ") and "Stellen" in out and len(out) < 60
    assert mehrzeilig("2**64") == "18446744073709551616"
