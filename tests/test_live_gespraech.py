# ruff: noqa: F811
"""Gespräch statt Einzelbefehl: Bezug auf das, was gerade war, verhörte Programmnamen, halb verstandene Sätze. Das Modell ist durch feste Antworten ersetzt."""
import asyncio
import time

import pytest
from test_live_lokal import Fenster, el, ended, lokal  # noqa: F401 – lokal ist eine Fixture
from test_live_plan import Fensterplatz, modell  # noqa: F401

from flexano import live, live_apps, live_plan
from flexano.live_linux import Win


def nacheinander(desk, *saetze, lv=None):
    """Mehrere Ansagen an dieselbe Live-Steuerung, jede ein eigener Auftrag – so wie am Mikrofon"""
    lv = lv or live.Live(None, desk)
    fragen, infos = [], []

    async def main():
        for s in saetze:
            await lv.start(s)
            while not ended(lv):
                if lv.state == "frage":
                    fragen.append(lv.question["text"])
                    await lv.stop("Test-Ende")
                await asyncio.sleep(0.01)
            infos.append(lv.info or lv.log[-1]["text"])
    asyncio.run(asyncio.wait_for(main(), 20))
    return lv, infos, fragen


@pytest.fixture
def start(modell, monkeypatch):
    """Programme „öffnen“, ohne etwas zu starten: Ein Fenster kommt dazu."""
    opened: list = []
    desk = Fensterplatz(Win(1, "Brief", "xed", "xed", 5))

    def auf(app):
        opened.append(app.name)
        desk.wins.insert(0, Win(10 + len(opened), app.name, app.name.lower(), app.name.lower(), 9))
    monkeypatch.setattr(live_apps, "open", auf)
    monkeypatch.setattr(live.Live, "_windows_of", lambda self, app: [w for w, _ in self.desk.windows() if w.title == app.name])
    modell[0][:] = ["unklar"]
    return desk, opened


@pytest.mark.parametrize("satz", ["Gut, schließen wieder.", "Schließ ihn wieder", "Mach ihn wieder zu.", "Super, danke. Jetzt schließ ihn wieder.", "Das kannst du jetzt wieder zumachen.", "Den brauch ich nicht mehr"])
def test_schliesst_was_zuletzt_dran_war(start, satz):
    desk, opened = start
    lv, infos, _ = nacheinander(desk, "Öffne Firefox", satz)
    assert opened == ["Firefox"] and desk.taten == [("close", 11)] and infos[-1] == "Fertig.", (infos, desk.taten)


def test_zeig_ihn_mir_und_rechne(start):
    desk, opened = start
    lv, infos, _ = nacheinander(desk, "Öffne Firefox", "Zeige ihn mir und dann rechne 8 plus 3.", "Und jetzt minus fünf", "Wie viel ist das mal zwei?")
    said = [m["text"] for m in lv.log]
    assert opened == ["Firefox"] and "8+3 = 11" in said and "11-5 = 6" in said and "6*2 = 12" in said, said


@pytest.mark.parametrize("satz", ["Mein Bruder schließt ihn immer ab", "Er hat ihn gestern zugemacht", "Schließ ihn nicht", "Mach die Tür zu", "Sie macht ihn bestimmt wieder zu", "Die Katze will ihn wieder haben"])
def test_erzaehltes_schliesst_nichts(start, satz):
    desk, _ = start
    nacheinander(desk, "Öffne Firefox", satz)
    assert not desk.taten


def test_nach_einer_viertelstunde_ist_ihn_niemand_mehr(start):
    desk, _ = start
    lv, _, _ = nacheinander(desk, "Öffne Firefox")
    lv.about -= live.MEMORY + 1
    lv.lasted -= live.MEMORY + 1
    nacheinander(desk, "Schließ ihn wieder", lv=lv)
    assert not desk.taten


def test_ich_meinte_das_andere(start):
    desk, opened = start
    nacheinander(desk, "Öffne Firefox", "Nein, ich meinte Chrome", "Nicht Chrome, sondern den Texteditor")
    assert opened == ["Firefox", "Google Chrome", "Texteditor"]


@pytest.fixture
def mehr(start, monkeypatch):
    pool = [*live_apps.apps(), live_apps.App("claude.desktop", "Claude", ["Claude"]), live_apps.App("docker.desktop", "Docker Desktop", ["Docker Desktop"], risky=True)]
    monkeypatch.setattr(live_apps, "apps", lambda refresh=False: pool)
    return start


@pytest.mark.parametrize("satz", ["Öffne Cloud", "Starte mal Klaut bitte", "Mach mal Cloud auf", "Okay, öffne Cloud für mich"])
def test_verhoerter_name_oeffnet_das_programm_und_sagt_es(mehr, satz):
    desk, opened = mehr
    lv, _, fragen = nacheinander(desk, satz)
    assert opened == ["Claude"] and not fragen and any("Claude öffnen" in m["text"] for m in lv.log)


def test_knopf_der_wirklich_so_heisst_geht_vor(mehr):
    desk, opened = mehr
    desk.items = [el(1, "Cloud"), el(2, "Lokal")]
    nacheinander(desk, "Öffne Cloud")
    assert desk.acts == [("click", "Cloud")] and not opened


def test_heikles_programm_nur_dem_klang_nach_braucht_den_knopf(mehr):
    desk, opened = mehr
    lv = live.Live(None, desk)

    async def main():
        await lv.start("Öffne Dogger Desktop")
        end = time.time() + 5
        while lv.state != "frage" and time.time() < end:
            await asyncio.sleep(0.01)
        assert lv.question["kind"] == "erlauben" and not lv.question["voice"]  # ein gesprochenes Ja reicht hier nicht
        await lv.stop("Test-Ende")
    asyncio.run(main())
    assert not opened


@pytest.mark.parametrize("wort", ["Datei", "Karte", "Paket", "Tür", "Fenster", "Schrift", "Klavier", "Clown", "Texas"])
def test_normale_woerter_klingen_nach_keinem_programm(mehr, wort):
    assert live_plan.alike(wort) == ""


def test_mehrere_mit_dem_klang_fragt_nach(mehr, monkeypatch):
    desk, opened = mehr
    pool = [*live_apps.apps(), live_apps.App("dienst.desktop", "Docker Service", ["Docker Service"], risky=True)]
    monkeypatch.setattr(live_apps, "apps", lambda refresh=False: pool)
    _, _, fragen = nacheinander(desk, "Öffne Dogger")
    assert not opened and "Docker Desktop" in fragen[0] and "Docker Service" in fragen[0]


@pytest.mark.parametrize("satz,soll", [
    ("Öffne Firefox, rechne zwanzig minus acht und schließ ihn wieder", ["open", "Rechne 20-8", "close"]),  # „ihn“ aus demselben Satz
    ("Wär nett, wenn du mal Firefox aufmachst", ["open"])])
def test_bezug_und_hoeflichkeit_im_satz(mehr, satz, soll):
    jobs = live_plan.patterns(satz, live.Live(None, mehr[0])._fixed_steps)
    assert jobs and len(jobs) == len(soll) and all("irefox" in str(j) for j in (jobs[0], jobs[-1])), jobs


def test_mehrere_auftraege_schliessen_nicht_das_falsche(mehr):
    """„Schließen und dann Musik an“ schloss das Musikprogramm."""
    assert live_plan.close("Schließen und dann Firefox an") is None


def test_weiterrechnen():
    for satz, soll in (("Und jetzt minus fünf", "11-5"), ("Rechne das mal durch zwei", "11/2"), ("Das Ergebnis mal zwei bitte", "11*2")):
        assert live_plan.context(satz, "", "11") == {"do": "calc", "text": soll}, satz
    for satz in ("Es sind minus fünf Grad draußen", "Wir sind zu fünft minus Lisa"):
        assert live_plan.context(satz, "", "11") is None, satz


def test_klares_machen_und_nach_dem_rest_fragen(start):
    desk, opened = start
    lv, infos, _ = nacheinander(desk, "Öffne Firefox und dann mach mir da so das Ding halt")
    assert opened == ["Firefox"] and "Den Teil" in infos[0] and "Fertig" not in infos[0]


def test_nichts_halbes_bei_heiklem_klick_oder_rueckzieher(start):
    desk, opened = start
    desk.items = [el(1, "Speichern")]
    nacheinander(desk, "Klick auf Speichern und dann mach mir da so das Ding halt", "Öffne Firefox und lösch alles", "Öffne Firefox, nein, doch nicht")
    assert not opened and not desk.acts


def test_antwort_ueber_sich_selbst_ist_wahr(start):
    """Das kleine Modell erfand hier Taten („Ich habe minus fünf eingetippt“)."""
    desk, _ = start
    lv, infos, _ = nacheinander(desk, "Was hast du gerade gemacht?", "Öffne Firefox", "Was hast du gerade gemacht?", "Du verstehst mich nicht")
    assert "nichts gemacht" in infos[0] and "Firefox" in infos[2] and "tut mir leid" in infos[3] and "Firefox" in infos[3]


def test_nicht_verstanden_hilft_weiter_und_verlauf_bleibt(start):
    desk, _ = start
    lv, infos, _ = nacheinander(desk, "Öffne Firefox", "Du sollst das ja mehr oder weniger so aufbauen und so")
    assert "nicht verstanden" in infos[1] and "Schließ Firefox" in infos[1]
    assert [m["text"] for m in lv.log if m["who"] == "du"] == ["Öffne Firefox", "Du sollst das ja mehr oder weniger so aufbauen und so"]
