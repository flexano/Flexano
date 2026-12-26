"""Der Rechner: rechnet exakt (mit Brüchen statt gerundeten Kommazahlen), versteht deutsche und englische Schreibweise
und kann sich nicht festrechnen – jede Rechenart hat eine Obergrenze.

    1.234,56 + 1        → 1235.56          19% von 250   → 47.5          250 + 19%  → 297.5
    0,1 + 0,2           → 0.3              log(8, 2)     → 3             5!         → 120
    Miete = 850 / Strom = 75 / Summe = Miete + Strom   (mehrere Zeilen, Namen sind danach benutzbar)

Eigener kleiner Parser: Es wird nie Python-Code ausgeführt.
"""
from __future__ import annotations

import math
import re
from decimal import Context, Decimal
from fractions import Fraction

MAX_BITS = 60_000  # größer werden Zwischenergebnisse nicht (rund 18.000 Stellen)
MAX_LEN = 4000


class Unklar(ValueError):
    """Verständliche Meldung, warum etwas nicht geht."""


class _Prozent:
    """„19%“: allein 0,19 – hinter + oder − aber ein Anteil des Wertes davor."""

    def __init__(self, part):
        self.part = part


def _exact(v) -> Fraction | None:
    return v if isinstance(v, Fraction) else None


def _check(v):
    if isinstance(v, Fraction):
        if max(v.numerator.bit_length(), v.denominator.bit_length()) > MAX_BITS:
            raise Unklar("das Ergebnis ist zu groß")
    elif isinstance(v, complex):
        raise Unklar("das ist keine reelle Zahl")
    elif math.isnan(v) or math.isinf(v):
        raise Unklar("das Ergebnis ist zu groß oder nicht bestimmt")
    return v


def _whole(v) -> int:
    f = v if isinstance(v, Fraction) else Fraction(v).limit_denominator(10**9)
    if f.denominator != 1:
        raise Unklar(f"{show(v)} ist keine ganze Zahl")
    return f.numerator


def _pow(a, b):
    b_exact = _exact(b)
    if _exact(a) is not None and b_exact is not None and b_exact.denominator == 1:
        n = b_exact.numerator
        if max(a.numerator.bit_length(), a.denominator.bit_length()) * abs(n) > MAX_BITS and a not in (0, 1, -1):
            raise Unklar("das Ergebnis ist zu groß")
        return a ** n
    try:
        return _check(float(a) ** float(b))
    except OverflowError:
        raise Unklar("das Ergebnis ist zu groß") from None


def _sqrt(x):
    if x < 0:
        raise Unklar("aus einer negativen Zahl gibt es keine reelle Wurzel")
    if isinstance(x, Fraction):
        a, b = math.isqrt(x.numerator), math.isqrt(x.denominator)
        if a * a == x.numerator and b * b == x.denominator:
            return Fraction(a, b)
    return math.sqrt(x)


def _factorial(x):
    n = _whole(x)
    if n < 0:
        raise Unklar("Fakultät gibt es nur für 0, 1, 2, …")
    if n > 5000:
        raise Unklar("das Ergebnis ist zu groß")
    return Fraction(math.factorial(n))


def _comb(n, k, fn=math.comb):
    n, k = _whole(n), _whole(k)
    if n > 20_000 or k > 5000:
        raise Unklar("das Ergebnis ist zu groß")
    return Fraction(fn(n, k))


def _round(x, digits=Fraction(0)):
    """Kaufmännisch runden (2,5 → 3), nicht „zur geraden Zahl“ wie Python."""
    d = _whole(digits)
    if abs(d) > 1000:
        raise Unklar("so viele Stellen gehen nicht")
    f = x if isinstance(x, Fraction) else Fraction(repr(x))
    scaled = abs(f) * Fraction(10) ** d
    return Fraction(math.floor(scaled + Fraction(1, 2))) / Fraction(10) ** d * (1 if f >= 0 else -1)


def _log(x, base=None):
    if x <= 0:
        raise Unklar("Logarithmen gibt es nur für Zahlen über 0")
    if base is None:
        return math.log(x)
    if base in (2, 10):
        return math.log2(x) if base == 2 else math.log10(x)
    return math.log(x) / math.log(base)


def _mean(*xs):
    return sum(xs, Fraction(0)) / len(xs)


def _f(fn):
    return lambda *a: fn(*(float(x) for x in a))


# Name → (Funktion, höchstens so viele Angaben; None = beliebig)
FUNCS = {
    "sqrt": (_sqrt, 1), "wurzel": (_sqrt, 1), "cbrt": (_f(math.cbrt), 1), "abs": (abs, 1), "betrag": (abs, 1),
    "round": (_round, 2), "runden": (_round, 2), "floor": (lambda x: Fraction(math.floor(x)), 1), "ceil": (lambda x: Fraction(math.ceil(x)), 1),
    "int": (lambda x: Fraction(math.trunc(x)), 1), "trunc": (lambda x: Fraction(math.trunc(x)), 1),
    "min": (min, None), "max": (max, None), "sum": (lambda *x: sum(x, Fraction(0)), None), "summe": (lambda *x: sum(x, Fraction(0)), None),
    "mean": (_mean, None), "avg": (_mean, None), "mittelwert": (_mean, None), "durchschnitt": (_mean, None),
    "factorial": (_factorial, 1), "fakultät": (_factorial, 1), "comb": (_comb, 2), "binom": (_comb, 2),
    "perm": (lambda n, k: _comb(n, k, math.perm), 2),
    "gcd": (lambda *x: Fraction(math.gcd(*map(_whole, x))), None), "ggt": (lambda *x: Fraction(math.gcd(*map(_whole, x))), None),
    "lcm": (lambda *x: Fraction(math.lcm(*map(_whole, x))), None), "kgv": (lambda *x: Fraction(math.lcm(*map(_whole, x))), None),
    "mod": (lambda a, b: a % b, 2), "pow": (_pow, 2), "exp": (_f(math.exp), 1), "ln": (_log, 1), "log": (_log, 2),
    "log2": (lambda x: _log(x, 2), 1), "log10": (lambda x: _log(x, 10), 1), "lg": (lambda x: _log(x, 10), 1),
    "hypot": (_f(math.hypot), None), "atan2": (_f(math.atan2), 2), "degrees": (_f(math.degrees), 1), "radians": (_f(math.radians), 1),
    **{n: (_f(getattr(math, n)), 1) for n in ("sin", "cos", "tan", "asin", "acos", "atan", "sinh", "cosh", "tanh", "asinh", "acosh", "atanh")},
}
CONST = {"pi": math.pi, "π": math.pi, "e": math.e, "tau": math.tau}
WORDS = {"plus": "+", "minus": "-", "mal": "*", "hoch": "**", "durch": "/", "geteilt": "/", "von": "von", "of": "von", "x": "*"}
FILLER = {"euro", "eur", "usd", "dollar", "chf", "gbp"}
FOLLOWS = {"/": "durch"}  # „geteilt durch“ ist EIN Rechenzeichen

_DE = re.compile(r"\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:\.\d{3}){2,}(?![\d.,]\d)")        # 1.234,56 · 1.000.000
_EN = re.compile(r"\d{1,3}(?:,\d{3})+\.\d+|\d{1,3}(?:,\d{3}){2,}(?![\d.,]\d)")          # 1,234.56 · 1,000,000
_GAP = re.compile(r"\d{1,3}(?:[ \u00a0\u202f'’]\d{3})+(?!\d)(?:[.,]\d+)?")              # 1 000 000 · 1'000,50
_COMMA = re.compile(r"\d+,\d+")
_PLAIN = re.compile(r"0[xX][0-9a-fA-F]+|0[bB][01]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_WORD = re.compile(r"[^\W\d_²³¹][^\W²³¹]*")


class _Parser:
    def __init__(self, text: str, names: dict):
        self.s, self.i, self.names = text, 0, names
        self.comma_splits = False  # in log(8,2) trennt das Komma, in sqrt(2,5) ist es das Dezimalkomma
        self.depth = 0

    # ---- Zeichen
    def skip(self):
        while self.i < len(self.s) and (self.s[self.i].isspace() or self.s[self.i] in "€$£_"):
            self.i += 1
        m = _WORD.match(self.s, self.i)
        if m and m.group().lower() in FILLER:
            self.i = m.end()
            self.skip()

    def peek(self) -> str:
        """Nächstes Zeichen als Rechenzeichen, „0“ für eine Zahl, „a“ für einen Namen, leer am Ende."""
        self.skip()
        if self.i >= len(self.s):
            return ""
        c = self.s[self.i]
        if c.isdigit() and c not in "²³" or (c == "." and self.s[self.i + 1:self.i + 2].isdigit()):
            return "0"
        if self.s.startswith(("**", "//"), self.i):
            return self.s[self.i:self.i + 2]
        c = {"^": "**", "×": "*", "·": "*", "⋅": "*", "÷": "/", ":": "/", "−": "-", "–": "-", "[": "(", "]": ")"}.get(c, c)
        m = _WORD.match(self.s, self.i)
        if m:
            w = m.group().lower()
            if w in WORDS and w not in self.names:
                return WORDS[w]
            return "a"
        return c

    def take(self, want: str = "") -> str:
        got = self.peek()
        if want and got != want:
            raise Unklar(f"„{want}“ fehlt" + (f" vor „{self.s[self.i:self.i + 12]}“" if got else " am Ende"))
        m = _WORD.match(self.s, self.i)
        if m:
            self.i = m.end()
            if FOLLOWS.get(got):  # „geteilt durch“
                self.skip()
                m2 = _WORD.match(self.s, self.i)
                if m2 and m2.group().lower() == FOLLOWS[got] and m.group().lower() == "geteilt":
                    self.i = m2.end()
        else:
            self.i += 2 if self.s.startswith(("**", "//"), self.i) else 1
        return got

    def number(self) -> Fraction:
        for rx, drop, point in ((_DE, ".", ","), (_EN, ",", ".")):
            m = rx.match(self.s, self.i)
            if m and not (self.comma_splits and "," in m.group()):
                self.i = m.end()
                return Fraction(m.group().replace(drop, "").replace(point, "."))
        m = _GAP.match(self.s, self.i)
        if m and not (self.comma_splits and "," in m.group()):
            self.i = m.end()
            return Fraction(re.sub(r"[ \u00a0\u202f'’]", "", m.group()).replace(",", "."))
        m = None if self.comma_splits else _COMMA.match(self.s, self.i)
        if m:
            self.i = m.end()
            return Fraction(m.group().replace(",", "."))
        m = _PLAIN.match(self.s, self.i)
        self.i = m.end()
        t = m.group()
        if t[:2].lower() in ("0x", "0b"):
            return Fraction(int(t, 0))
        mant, _, ex = t.lower().partition("e")
        if ex and abs(int(ex)) > 5000:
            raise Unklar("die Zahl ist zu groß")
        return Fraction(mant.rstrip(".") or "0") * Fraction(10) ** int(ex or 0)

    # ---- Regeln
    def expr(self):
        self.depth += 1
        if self.depth > 80:
            raise Unklar("zu tief verschachtelt")
        v = self.term()
        while self.peek() in ("+", "-"):
            sign = 1 if self.take() == "+" else -1
            r = self.term()
            if isinstance(r, _Prozent):  # 250 + 19 % → 250 · 1,19
                base = self.plain(v)
                v = _check(base + sign * base * r.part)
            else:
                v = _check(self.plain(v) + sign * r)
        self.depth -= 1
        return v

    @staticmethod
    def plain(v):
        return v.part if isinstance(v, _Prozent) else v

    def term(self):
        v = self.unary()
        while True:
            op = self.peek()
            if op in ("*", "von"):
                self.take()
                v = _check(self.plain(v) * self.plain(self.unary()))
            elif op in ("/", "//", "%"):
                self.take()
                r = self.plain(self.unary())
                if r == 0:
                    raise Unklar("durch 0 teilen geht nicht")
                a = self.plain(v)
                v = _check(a / r if op == "/" else Fraction(a // r) if op == "//" else a % r)
            elif op in ("(", "a", "√"):  # 2(3+4) · 2 pi
                v = _check(self.plain(v) * self.plain(self.unary()))
            else:
                return v

    def unary(self):
        op = self.peek()
        if op in ("+", "-"):
            self.take()
            self.depth += 1
            if self.depth > 80:
                raise Unklar("zu tief verschachtelt")
            v = self.unary()
            self.depth -= 1
            if op == "+":
                return v
            return _Prozent(-v.part) if isinstance(v, _Prozent) else -v
        v = self.postfix()
        if self.peek() == "**":
            self.take()
            v = _check(_pow(self.plain(v), self.plain(self.unary())))
        return v

    def postfix(self):
        v = self.atom()
        while True:
            op = self.peek()
            if op == "!":
                self.take()
                v = _factorial(self.plain(v))
            elif op in ("²", "³"):
                self.take()
                v = _check(_pow(self.plain(v), Fraction(2 if op == "²" else 3)))
            elif op == "°":
                self.take()
                v = float(self.plain(v)) * math.pi / 180
            elif op == "%":  # Prozent – oder „Rest“ (17 % 5), wenn direkt eine Zahl folgt
                here = self.i
                self.i += 1
                if self.peek() in ("0", "a", "(", "√"):
                    self.i = here
                    return v
                v = _Prozent(_check(self.plain(v) / 100))
            else:
                return v

    def atom(self):
        op = self.peek()
        if op == "0":
            return self.number()
        if op == "(":
            self.take()
            keep, self.comma_splits = self.comma_splits, False
            v = self.plain(self.expr())
            self.comma_splits = keep
            self.take(")")
            return v
        if op == "√":
            self.take()
            return _sqrt(self.plain(self.atom()))
        if op == "a":
            m = _WORD.match(self.s, self.i)
            raw, w = m.group(), m.group().lower()
            self.i = m.end()
            if w in self.names:
                return self.names[w]
            if self.peek() == "(" and w in FUNCS:
                return self.call(w)
            if w in ("wurzel",):  # „Wurzel aus 16“
                self.skip()
                m = _WORD.match(self.s, self.i)
                if m and m.group().lower() in ("aus", "von"):
                    self.i = m.end()
                return _sqrt(self.plain(self.atom()))
            if w in CONST:
                return CONST[w]
            raise Unklar(f"„{raw}“ kenne ich nicht")
        raise Unklar(f"hier fehlt eine Zahl: „{self.s[self.i:self.i + 12]}“" if op else "am Ende fehlt eine Zahl")

    def call(self, name: str):
        fn, most = FUNCS[name]
        self.take("(")
        keep = self.comma_splits
        self.comma_splits = most != 1 and not self.semicolon_ahead()
        args = [self.plain(self.expr())]
        while self.peek() in (",", ";"):
            self.take()
            args.append(self.plain(self.expr()))
        self.comma_splits = keep
        self.take(")")
        if most is not None and len(args) > most:
            raise Unklar(f"{name}() nimmt höchstens {most} Angabe{'n' if most > 1 else ''}")
        try:
            v = fn(*args)
        except Unklar:
            raise
        except TypeError:
            raise Unklar(f"bei {name}() fehlt eine Angabe") from None
        except OverflowError:
            raise Unklar("das Ergebnis ist zu groß") from None
        except ValueError:
            raise Unklar(f"{name}() ist dafür nicht bestimmt") from None
        return _check(v if isinstance(v, (Fraction, float)) else Fraction(v))

    def semicolon_ahead(self) -> bool:
        """Trennt in dieser Klammer ein „;“? Dann ist das Komma ein Dezimalkomma: max(1,5; 2,5)"""
        level = 0
        for c in self.s[self.i:]:
            if c in "([":
                level += 1
            elif c in ")]":
                if not level:
                    return False
                level -= 1
            elif c == ";" and not level:
                return True
        return False


def rechne(text: str, names: dict | None = None):
    """Eine Rechnung → Fraction oder float. Wirft Unklar mit verständlicher Meldung."""
    text = re.sub(r"\s*=\s*\??\s*$", "", str(text).strip())
    if not text:
        raise Unklar("keine Rechnung")
    if len(text) > MAX_LEN:
        raise Unklar("die Rechnung ist zu lang")
    p = _Parser(text, names or {})
    v = p.plain(p.expr())
    if p.peek():
        raise Unklar(f"„{p.s[p.i:p.i + 12]}“ verstehe ich nicht")
    return v


def show(v) -> str:
    """Zahl → Text: ganze Zahlen und endliche Dezimalzahlen exakt, sonst 15 gültige Stellen."""
    if isinstance(v, float):
        return format(v, ".15g")
    if v.denominator == 1:
        if v.numerator.bit_length() > 6000:  # über 1.800 Stellen liest niemand
            digits = int(abs(v.numerator).bit_length() * math.log10(2)) + 1
            lead = Fraction(v.numerator, 10 ** (digits - 1))
            return f"≈ {float(lead):.10g}e+{digits - 1} (rund {digits} Stellen)"
        return str(v.numerator)
    d, twos, fives = v.denominator, 0, 0
    while d % 2 == 0:
        d, twos = d // 2, twos + 1
    while d % 5 == 0:
        d, fives = d // 5, fives + 1
    places = max(twos, fives)
    if d == 1 and places <= 30:
        n = str(abs(v.numerator) * 10 ** places // v.denominator).rjust(places + 1, "0")
        return ("-" if v < 0 else "") + n[:-places] + "." + n[-places:]
    ctx = Context(prec=15)
    x = ctx.divide(Decimal(v.numerator), Decimal(v.denominator)).normalize(ctx)
    return format(x, "f") if Decimal("1e-9") <= abs(x) < Decimal("1e21") else str(x).lower()


_LABEL = re.compile(r"^\s*([^\W\d_][\w ]*?)\s*(?::=|=(?!=))\s*(?=\S)(?!\?\s*$)")


def mehrzeilig(text: str) -> str:
    """Eine oder mehrere Rechnungen (je Zeile eine, „Name = …“ erlaubt) → Ergebnistext."""
    lines = [x for x in (raw.split("#")[0].strip() for raw in str(text).splitlines()) if x][:60]
    names: dict = {}
    out = []
    for line in lines:
        m = _LABEL.match(line)
        label, body = (m.group(1), line[m.end():]) if m else ("", line)
        try:
            v = rechne(body, names)
            if label:
                names[label.lower()] = v
            out.append(f"{label} = {show(v)}" if label else f"{body} = {show(v)}" if len(lines) > 1 else show(v))
        except Unklar as e:
            out.append(f"{line}: konnte nicht rechnen ({e})")
        except (ArithmeticError, RecursionError, ValueError) as e:
            out.append(f"{line}: konnte nicht rechnen ({type(e).__name__})")
    return "\n".join(out) or "Keine Rechnung erkannt."
