# Änderungen

Neue Versionen erscheinen auf GitHub als „Release“ (z. B. `v1.0.1`). Flexano findet sie selbst:
Einstellungen → Updates, oder im Terminal `flexano update`. Deine Daten bleiben dabei immer erhalten.

Flexano ist **Beta**: Es funktioniert, wird aber noch weiterentwickelt. Es gibt automatische Tests (Sicherheit,
Schlafen, Apps) und einen Kurztest für Windows, Mac und Linux – auch für das Update von der vorherigen Version.

## 2.1.0 – Schlank starten, sicherer arbeiten
**Bitte aktualisieren – diese Version schließt eine Sicherheitslücke.**

**Sicherer**
- **Freigabe von Befehlen:** Bestimmte Befehle konnten ohne Nachfrage laufen, wenn sie hinter einem harmlosen Befehl versteckt
  waren (neue Zeile, einzelnes „&“) oder ein harmloses Programm zum Löschen benutzten (`find -delete`). Jetzt läuft nur noch
  ohne Nachfrage, was Flexano vollständig versteht
- **Schlüssel bleiben geheim:** Befehle und andere Werkzeuge kommen nicht mehr an gespeicherte Keys, Tresor und Anmeldungen –
  unabhängig davon, welche Ordner freigegeben sind. Zugriffe auf Flexanos private Daten werden immer nachgefragt, auch bei „Voll“
- **Zweites Netz:** Bekannte Schlüssel werden aus Werkzeug-Ergebnissen entfernt, bevor die KI sie sieht
- „Immer erlauben“ merkt sich keine Programme mehr, die löschen oder beliebige andere Befehle starten
- Adressen und Weiterleitungen prüfen Flexano und die Handy-App genauer

**Neu: Live-Steuerung** (Extra-Funktion, erst einschalten)
- **Mach es für mich:** Sag oder schreib, was du willst. Flexano sieht den Bildschirm, klickt und tippt selbst, und du kannst
  jederzeit dazwischenreden. **Zeig es mir:** Flexano markiert, wo du klicken musst, und wartet auf dich
- **In Stufen:** Klare Befehle wie „Öffne den Taschenrechner und rechne 5 + 3“, „Speichern“ oder „Scroll nach unten“ versteht Flexano
  selbst – sofort, ohne KI und ohne Limit. Alles andere bekommt zuerst ein Textmodell: Es sieht kein Bild, sondern eine kurze Liste der
  sichtbaren, passenden Knöpfe und Felder, und nennt nur die Nummer. Die genaue Stelle kommt vom System. Erst wenn das nicht reicht,
  sieht das Bild-Modell den Bildschirm. Den Verbrauch zeigt Flexano bei jedem Schritt (Knopfliste unter Windows noch ungetestet). Oben rechts im Bild steht, welche Stufe gerade arbeitet. Die Schutzregeln gelten in jeder Stufe
- **Nur dieser PC (Voreinstellung):** Flexano versteht Ansagen, findet Knöpfe, Felder, Schalter und Menüpunkte und hört zu, ohne Internet und ohne
  Limit. Passt mehreres, fragt es nach; passt nichts, sagt es das. „Zeig Nummern“ beschriftet alles Klickbare, danach reicht „Klick 7“.
  Wer mag, erlaubt zusätzlich KI-Anbieter (Stufe 2 und 3). Sprache ohne Internet braucht faster-whisper samt Modell auf dem PC
- **Gratis-KI, nur Text (zum Einschalten):** Ein großes Gratis-Modell (Groq, sonst NVIDIA) kennt das Gespräch, deine Programme und was offen ist, und plant selbst mehrere Schritte.
  Es bügelt Verhörer aus dem Zusammenhang aus, versteht Korrekturen („Nein, ich meinte Firefox, mach das andere wieder zu“), schreibt Texte, liest dir das vordere Fenster vor,
  sieht nach, was in Docker läuft, und versucht es anders, wenn etwas nicht klappt. Hinaus geht nur Text, nie Ton oder Bilder. Klare kurze Befehle laufen weiter ohne KI.
  Es werden nur Gratis-Modelle benutzt; sind alle am Limit, übernimmt der PC. Hat es Text vom Bildschirm gesehen, startet, schließt und sucht Flexano nichts mehr, was du nicht selbst gesagt hast, ohne zu fragen
- **Liest auch, was Programme nicht hergeben:** Chrome und viele andere Programme verraten ihren Text nicht. Ist Tesseract mit Deutsch vorhanden, liest Flexano ihn aus dem Bild des vorderen
  Fensters, in ein bis zwei Sekunden. Das Bild bleibt auf dem PC und wird nicht gespeichert. Gesperrte Programme, erkannte Passwort-Felder und Fenster, die darüber liegen, sind vorher schwarz
- **Verbessern statt anhängen:** „Nein, schreib …“ ersetzt genau das, was Flexano zuletzt selbst getippt oder gesucht hat, eine Suche im selben Reiter. Hast du dort inzwischen selbst etwas geändert,
  löscht es nichts ohne deinen Klick. „Schreib noch dazu …“ hängt weiter an. „Gib ein, wer …“ wird immer eingetippt und nicht mehr beantwortet
- **Versteht, was du meinst:** Das Sprachmodell auf dem PC liest den ganzen Satz und wählt aus allen Handlungen, statt nur feste Sätze zu kennen. „Ich muss was ausrechnen“ öffnet den Taschenrechner. Es bekommt nur, was du sagst, nie Text vom Bildschirm
- **Merkt sich, worum es geht:** „Schließ ihn wieder“, „Zeig ihn mir und dann rechne 8 plus 3“, „Und jetzt minus fünf“ oder „Nein, ich meinte Chrome“ beziehen sich auf das, was gerade war (eine Viertelstunde lang). Auch der Gesprächsverlauf bleibt stehen
- **Macht, was klar ist, und fragt nach dem Rest:** Bisher scheiterte an einem unklaren Halbsatz der ganze Auftrag. Bei Klicks und Eingaben gilt weiter: ganz oder gar nicht
- **Verhörte Programmnamen:** „Öffne Cloud“ öffnet Claude, wenn kein Programm und kein sichtbarer Knopf so heißt. Flexano sagt dazu, wie es dich verstanden hat. Terminal und Systemverwaltung öffnet es nach dem Klang nur per Knopf
- **Ehrliche Antworten über sich selbst:** „Was hast du gerade gemacht?“ beantwortet Flexano aus dem, was wirklich passiert ist, nicht mit dem Sprachmodell
- **Mehr Handlungen:** Lautstärke, Helligkeit, Musik und Video, Fenster schließen, vergrößern und ablegen, Schreibtisch zeigen, „noch weiter“
- **Nichts Heikles auf Zuruf:** Löschen, kaufen, verschicken, anrufen, installieren und ausschalten macht Flexano nicht aus einem Satz heraus
- **Fensterbefehle kommen an:** Unter Linux ging das Nach-vorne-Holen und Minimieren manchmal verloren
- **Suchen und eingeben:** „Such nach …“, „Gib in Firefox ein, …“, „Such auf YouTube nach …“. Was du suchst, bleibt ganz, auch mit „und“, Komma oder „Jr.“
- **Besser hören:** Mit Parakeet v3 (muss vorhanden sein) werden ganze Sätze deutlich seltener verhört. Töne und Geräusche erkennt Flexano als solche
- **Dazwischenreden:** Redest du, während Flexano vorliest, verstummt es sofort. Bei einem Ton redet es weiter. „Hör auf zu reden“ geht auch
- **Kein Tippen ins falsche Fenster:** Schiebt sich beim Tippen ein anderes Fenster davor, zum Beispiel eine Passwort-Abfrage, hört Flexano sofort auf
- **Reden, wie man redet:** „Alter, öffnet Firefox“, „Mach mal das Terminal auf“, „Firefox bitte“ oder „Öffne die Konsole“ werden verstanden
- **„Ja“ sagen statt klicken:** Willst du ein Terminal oder eine Systemverwaltung öffnen, reicht ein gesprochenes „Ja“. Senden, Kaufen, Löschen,
  Installieren und Eingaben ins Terminal erlaubst du weiter nur mit dem Knopf
- **Einfach fragen:** „Wie geht es dir?“ oder „Wo liegt Rom?“ beantwortet ein kleines Sprachmodell auf dem PC (llama.cpp, muss vorhanden sein).
  Seine Antworten sind nur Text und lösen nie etwas aus. Bei Fakten irrt es sich öfter; Uhrzeit und Datum kennt Flexano selbst
- **Einstellbar:** Maus benutzen oder Knöpfe direkt auslösen (Windows: nur mit Maus), Mikrofon nach einem Auftrag, Zeit zum Abbrechen
- **„Fertig“ nur, wenn es stimmt:** Geht kein Fenster auf oder wirkt ein Klick nicht erkennbar, sagt Flexano das
- **Kein Klick auf Verdacht:** Bild-Modelle zielen ungenau. Ein Klick aus dem Bild geht nur, wenn das System an der Stelle genau das gesuchte
  Element bestätigt. Sonst zeigt dir Flexano die Stelle und klickt erst nach „Erlauben“ – und nur, wenn dort dann noch dasselbe liegt
- **Gesperrte Programme:** Aus ihnen geht nichts an einen KI-Anbieter – im Bild sind sie schwarz, auch bei Bildschirmfotos aus dem Chat.
  Passwort-Manager sind immer gesperrt, weitere Programme trägst du auf der Seite „Live-Steuerung“ ein
- **Anhalten:** Esc, „Stopp“ oder der Knopf. Bewegst du die Maus, macht Flexano sofort Pause
- **Fragt vorher:** vor Senden, Kaufen, Löschen, Installieren, Zustimmen und Eingaben ins Terminal. Unter Windows und Linux (X11) zählt
  dafür der echte Name des Knopfs, nicht nur, was die KI behauptet. Passwort-Felder füllt es nie aus, das eigene Dashboard bedient es nie
- **Linux:** Fenster, Terminals und Passwort-Abfragen erkennt Flexano selbst; Knopfnamen und Passwort-Felder kommen über die
  Barrierefreiheit (AT-SPI). Chrome und Firefox liefern sie nur, wenn die Barrierefreiheit eingeschaltet ist. Ziehen mit der Maus geht jetzt auch
- Braucht ein Modell, das Bilder versteht. Wie schnell und treffsicher es ist, hängt vom Modell ab. Bilder werden nicht gespeichert,
  gehen aber laufend an den eingestellten Anbieter. Markierungen direkt auf dem Bildschirm gibt es unter Windows, sonst im Dashboard

**Modelle wechseln von selbst**
- Gibt es ein Modell beim Anbieter nicht mehr (z. B. Llama 4 Scout bei Groq seit 17.07.2026), nimmt Flexano sofort das nächste
  eingetragene – oder holt die aktuelle Modellliste, testet Ersatz und arbeitet weiter. Gilt für alle Rollen. Du siehst nur kurz
  „Modell gewechselt: alt → neu“. Aus den Einstellungen verschwindet das alte Modell erst, wenn der Ersatz funktioniert
- Bei Limits und kurzen Störungen wird nichts umgestellt. Von einem kostenlosen Modell wechselt Flexano nie still zu einem
  kostenpflichtigen, sondern sagt Bescheid
- Bild-Modelle werden mit einem kleinen Testbild geprüft, nicht nur am Namen erkannt. Neues Bild-Modell bei Groq: Qwen 3.8 27B
- Live-Steuerung: Bilder gehen quadratisch aufgefüllt ans Modell, damit Klicks auch bei breiten Bildschirmen in der Höhe stimmen
- Live-Steuerung, zweiter Blick: Bei Modellen, die nicht nachweislich genau treffen, sieht Flexano vor dem Klick einen vergrößerten
  Ausschnitt um die Stelle an und bestimmt sie genauer (Einstellung „Live-Steuerung: zweiter Blick“: auto, an, aus)
- Sucht Flexano Ersatz für ein verschwundenes Modell, läuft die Suche im Hintergrund weiter, statt nach 45 Sekunden neu anzufangen.
  Die Live-Steuerung zeigt solange „Suche neues Modell …“; Esc stoppt weiter sofort
- Live-Steuerung bei Limits: Flexano wartet die vom Anbieter genannte Zeit (höchstens eine Minute) und macht dann weiter, statt
  aufzugeben. Fehler werden kurz genannt („qwen3.8-27b: Limit“) statt als rohe Meldung
- Linux: Flexanos eigene Mausbewegung galt fälschlich als „Du hast die Maus genommen“ (jeder Zwischenschritt dauert dort einige
  Millisekunden). Jetzt prüft Flexano am Ende jeder Bewegung, ob die Maus am Ziel steht – greift jemand ein, wird nicht geklickt
- Das eigene Fenster erkennt Flexano unter Linux nur noch an der Fensterklasse, sonst am Titel genau „Flexano“ – ein Chat oder eine
  Datei, deren Titel mit „Flexano“ beginnt, gilt nicht mehr als Flexano-Fenster. Enter in KI-Chats (Claude, Gemini, Copilot …)
  wird wie in anderen Chats vorher nachgefragt. Programme startet die Live-Steuerung bevorzugt über die Super-/Windows-Taste
- Mikrofon bleibt an: Einmal drücken, dann hört Flexano durchgehend zu, bis du nochmal drückst – in der Live-Steuerung, unter
  „Sprechen“ und im Chat. „Stopp“ oder „Nein“ verwirft einen gerade gehörten Live-Auftrag. Fällt die Spracherkennung dreimal
  hintereinander aus, geht das Mikrofon aus
- Aufträge wie „Schalte die Untertitel ein“ wurden als Erkennungsfehler verworfen. Endete ein Live-Auftrag ohne einen Klick, blieb
  das Flexano-Fenster minimiert
- „Programm öffnen“: Die Live-Steuerung startet Programme direkt aus dem Startmenü, ohne Zielen. Nur installierte Programme, keine
  Befehle oder Zusätze. Terminals, Systemverwaltung und Programme, die du nicht selbst genannt hast, nur nach Klick auf „Erlauben“;
  passen mehrere, fragt Flexano nach. **Unter Windows noch ungetestet**
- Mikrofon an ist immer zu sehen: rote Leiste auf jeder Seite, Fenstertitel und ein Schild oben auf dem Bildschirm (Linux mit X11;
  unter Windows noch ungetestet). Nach 10 Minuten ohne Sprache geht es aus, einstellbar unter „Sprechen“. Das Weckwort bleibt an
- Gesprochenes „Ja“ oder „Immer“ erlaubt nirgends mehr etwas (einzige Ausnahme: in der Live-Steuerung ein selbst genanntes Programm öffnen), auch nicht unter „Sprechen“, im Anruf oder als Sprachnachricht
- Zweiter Blick wartet kurze Limits ab. Ein Tageslimit wird genannt, statt darauf zu warten. Eine Pause oder neue Ansage während des
  Wartens bricht den Auftrag nicht mehr ab
- Live-Steuerung mit Mikrofon: Füllsätze wie „Ja, ja, ja“ starten nichts mehr. Gesprochenes wird vor dem Start kurz angezeigt
  und lässt sich abbrechen; während Flexano arbeitet, gelten Ansagen weiter sofort

**Schlanker**
- **Extra-Funktionen mit Schalter** (Einstellungen → Extra-Funktionen): Projekte, Galerie & Medien, 3D-Werkstatt, Fernseher, GitHub,
  Team, Plan & Regeln, Browser und Anzeige stehen nur noch im Menü, wenn du sie einschaltest. Neue Installationen starten schlank
- **Beim Update bleibt an, was du schon benutzt.** Beim Ausschalten wird nichts gelöscht
- Braucht eine Aufgabe eine ausgeschaltete Funktion, fragt Flexano, ob es sie einschalten darf
- Die KI bekommt nur noch die Werkzeuge eingeschalteter Funktionen

**Der Assistent selbst**
- **Schneller und sparsamer:** Meist reicht eine Anfrage je Nachricht. Bisher gingen die Beschreibungen aller Werkzeuge bei jeder Frage mit und
  sprengten die Limits der Gratis-Zugänge. Jetzt kommen nur die passenden mit, fehlende holt sich das Modell selbst
- **Antworten erscheinen beim Schreiben** und gehen nach einer Unterbrechung weiter: Seite neu geladen, WLAN weg oder am Handy weitergelesen – nichts geht verloren
- **Mehrere Gespräche gleichzeitig:** Während eines arbeitet, kannst du im nächsten schon weitermachen. Die Liste zeigt, wo gerade etwas läuft
- **Abbrechen** behält, was schon geschrieben ist, und stoppt auch abgegebene Teilaufgaben. Ein Nein stoppt, was danach noch gekommen wäre
- **Rückfragen zeigen alles:** Du siehst den ganzen Inhalt, bevor du etwas erlaubst, auch beim Sprechen, im Anruf und auf dem Handy. „Immer erlauben“ gilt nur für genau
  diese Aktion, bei Heiklem nur für das Gespräch
- **Inkognito** merkt sich das Gespräch, solange es offen ist. Gespeichert wird weiterhin nichts
- **Gelöschte Gespräche** liegen 30 Tage im Papierkorb
- **Gründlichere Recherche:** Mehrere Suchen gleichzeitig, höchstens zwei Treffer je Webseite, echte Quellenliste. Erfundene Quellen fliegen raus
- **Suche im Internet ohne Key und Konto** über You.com und Exa; danach Bing, DuckDuckGo und Wikipedia

**Neu: Dateien aufräumen**
- „Räum meinen Download-Ordner auf“: Flexano verschiebt, benennt um und sortiert viele Dateien auf einmal. Du bekommst **eine** Rückfrage mit jedem Namen
- Überschrieben wird nie etwas. Was weg soll, kommt für 30 Tage in den Papierkorb, und jedes Aufräumen lässt sich als Ganzes zurücknehmen
  (Einstellungen → Sicherung & Papierkorb → „Aufgeräumte Dateien“)
- „Was belegt so viel Platz?“ zeigt große, alte und doppelte Dateien, leere Ordner und abgebrochene Downloads
- Systemordner, Schlüssel und Flexanos eigene Daten rührt es nicht an

**Neu: Was heute noch geht**
- Unter „Modelle & Keys“ und „Nutzung & Kosten“ steht, wie viele Anfragen du heute noch hast, wann neue dazukommen und bis wann ein Modell Pause macht. `/status` zeigt es auch
- Pausen dauern genau so lange, wie der Anbieter sagt

**Live-Steuerung kann mehr**
- **Der Assistent hilft mit:** Was keinen Bildschirm braucht (Termin eintragen, etwas nachsehen, eine Notiz), erledigt er nebenbei. Er benutzt dieselben Modelle und dasselbe
  Gedächtnis wie der Chat, aber nie Maus, Tastatur oder Terminal. Eingeschaltet ab Werk, abschaltbar mit „Assistent hilft mit“ auf der Seite „Live-Steuerung“
- **Diktat:** „Schreib mit“ tippt, was du sagst, bis „Diktat Ende“. Läuft ohne KI, der Text bleibt auf dem PC
- **Fenster nebeneinander**, Rechts- und Doppelklick in eigenen Worten. Gleich benannte Knöpfe bekommen Nummern
- Alles auch auf Englisch. Auf der Seite steht jetzt, was du alles sagen kannst

**Hören und Sprechen**
- Antworten werden schon vorgelesen, während sie geschrieben werden
- Aktuelle Stimmen und Erkennung bei OpenAI, Gemini, Mistral, ElevenLabs, Deepgram und Groq. Lange Aufnahmen gehen. Reine Geräusche verlassen den PC nicht
- Piper-Stimmen (offline) lassen sich auf der Seite „Sprechen“ herunterladen

**Automatik, Kalender und Notizen**
- **Zeitpläne in Worten:** „jeden zweiten Montag um 18:30“ oder „alle 2 Stunden von 8 bis 20 Uhr“. Flexano zeigt sofort, was es verstanden hat
- Fehlgeschlagene Läufe holt es nach. Erinnerungen kommen auch dann, wenn gerade kein Modell geht
- **Auslöser** (neue Datei, geänderte Webseite, Aufruf von außen) haben eine eigene Seite
- **Notizen:** frühere Fassungen und Papierkorb. Der Abgleich mit Notion, Hermes und OpenClaw verliert nichts mehr
- **Kalender am Handy:** Monat mit Tagesliste, Woche als Liste. Automatische Läufe sind zusammengefasst

**Bilder, Musik, Videos und 3D**
- Bilder über aktuelle Modelle bei NVIDIA, Pollinations, OpenAI und Gemini. Filtert ein Anbieter ein Bild heraus, sagt Flexano das, statt ein schwarzes zu zeigen
- Eigene Musik klingt voller. Ein Schnittplatz für Videos und Ton. Selbstgebautes sieht sich Flexano an, bevor es fertig meldet
- **3D-Werkstatt:** Schrift mit Umlauten, echte Maße in Millimetern, richtig herum für den Drucker. Beim Ändern bleiben angehängte Teile erhalten. Meshy läuft über die neue
  Schnittstelle (braucht dort ein bezahltes Konto)
- Die 3D-Ansicht rechnet nur noch, wenn sich etwas bewegt. Vorher bremste sie den PC, auch auf anderen Seiten

**Projekte, GitHub und Werkstatt**
- Eigene Bilder und Daten im Projekt, Test wie beim Nutzer, Veröffentlichen in einem Schritt und mit allen Dateien
- Eigene Erweiterungen laufen für sich und bremsen nichts mehr aus. Gelöschte liegen 30 Tage im Papierkorb

**PC, Browser und Apps**
- **Dateien finden und lesen:** Word, Excel, PowerPoint, PDF und mehr. Rechnen und Zeitangaben sind genauer
- **Eigener Browser:** ein Tab je Aufgabe, ganze Formulare auf einmal, Hoch- und Herunterladen. Cookie-Hinweise lehnt er ab
- **Apps (MCP)** starten nach einem Absturz von selbst neu und nennen den Grund. Ein Netzausfall meldet sie nicht mehr ab

**Lokale Modelle**
- Lange Gespräche werden nicht mehr still abgeschnitten. Aktuelle Empfehlungen, und das Herunterladen zeigt den Stand und lässt sich anhalten

**Kanäle und Handy**
- Dateien gehen in beide Richtungen. Rückfragen kommen wie im Dashboard, und Gespräche gehen nach einem Neustart weiter
- Der Tunnel baut sich nach einer Störung selbst wieder auf
- **Handy-App:** Lange Rückfragen öffnen erst die App, statt sich ungelesen erlauben zu lassen. Zu Hause geht es direkt übers WLAN. Alle Meldungen auch auf Englisch

**Updates und Sicherung**
- Hängt eine neue Version beim Start, geht Flexano von selbst auf die alte zurück. Der Fortschritt ist zu sehen
- **Sicherung** jede Woche von selbst, mit Einspielen auf Knopfdruck
- Einstellungen und Daten werden am Stück geschrieben. Ist eine Datei beschädigt, kommt sie aus der Sicherungskopie

**Oberfläche**
- Alles geht mit der Tastatur, Schrift und Kontraste sind besser lesbar, Englisch ist vollständig
- Einstellungen haben verständliche Namen statt Kürzel, und die Suche findet sie auch darüber

**Behoben**
- Die Suche unter „Mehr“ fand seit 2.0.0 keine Einstellungen mehr und fragte bei jedem Buchstaben den Skill-Katalog ab
- Die Zahlen auf der Übersicht waren seit 2.0.0 unsichtbar
- Neue Angaben zu dir hielt das Gedächtnis manchmal für schon bekannt und merkte sie sich nicht
- Der Chat im Terminal wartete beim Beenden 20 Sekunden, wenn er vorher den eigenen Browser benutzt hatte
- `flexano-dev` fand auf demselben PC den Entwickler-Schlüssel nicht
- `pip install .` funktioniert (Fehler in `pyproject.toml`)

## 2.0.0 – Neuer Name: Flexano
- **FlexPlus heißt jetzt Flexano** – mit neuem Logo in den gewohnten Farben und neuer Projektseite auf GitHub
- **Deine Daten kommen mit:** Beim ersten Start wird `~/.flexplus` einmalig nach `~/.flexano` kopiert (Einstellungen,
  Keys, Chats, Gedächtnis). Der alte Ordner bleibt unverändert
- Die Handy-App ist eine neue App (`app.flexano`) – einmal installieren und neu koppeln
- Weckwort: „Flexano“

**Sicherer**
- **Signierte Updates:** Fertige Versionen werden nur eingespielt, wenn sie mit dem Flexano-Schlüssel unterschrieben sind
  und jede Datei dazu passt – sonst wird nichts verändert
- **Feste, geprüfte Paketversionen** (`constraints.txt`) bei Installation und Update
- **Modus „Voll“ endet nach 24 Stunden** von selbst und wird wieder „Klug“ (einstellbar, 0 = nie)
- **Tresor-Schlüssel im Schlüsselbund** des Betriebssystems – einschaltbar unter Einstellungen → Sicherheit (der Umzug läuft dann automatisch)

**Zuverlässiger**
- **Abgefangene Fehler** werden gemerkt und im Doktor angezeigt, statt still zu verschwinden
- Video-Funktion lädt das fehlende Playwright-FFmpeg bei Bedarf selbst nach
- Behoben: Die Programmliste („Installierte Programme“) war nicht erreichbar; ein Bearbeiten-Befehl in der
  Medien-Werkstatt lief unter Python 3.10/3.11 nicht
- Installer: Symbole werden übersprungen, wenn der Ordner fehlt (statt Abbruch)

**Für Mitmachende**
- Code-Prüfung mit ruff auf GitHub, Server und Dashboard in übersichtliche Bereiche aufgeteilt
  (`flexano/routen/`, `flexano/web/js/`), Anleitung in [CONTRIBUTING.md](CONTRIBUTING.md)
- README: Kosten, Lizenz und Haftung; Lizenzen aller Bestandteile geprüft (alle frei, auch kommerziell)

## 1.9.18 – Aufgeräumt (gleiche Funktion, weniger Ballast)
- Ungenutzten Code entfernt (3 alte Funktionen, 9 unbenutzte Imports, 28 Übersetzungen, die nirgends mehr vorkommen) –
  an der Funktion ändert sich nichts (alle Tests, Oberflächen- und Doktor-Prüfungen wie vorher)
- Datenschutz-/Rechte-Prüfung erneut für die komplette Geschichte: keine Schlüssel, keine privaten Daten;
  Marken- und Lizenzhinweise ergänzt (u. a. WhatsApp, Tailscale, Cloudflare, Kotlin, Lucide in der App)

## 1.9.17 – Nachtrag
- Englische Übersetzung des Chat-Hinweises ergänzt (fehlte in 1.9.16)

## 1.9.16 – Chat am Handy ohne Scrollen
- **Eingabefeld:** Hinweise passen immer in eine Zeile (am Handy kurz: „Noch etwas ergänzen …“) – man muss im Feld nie mehr scrollen
- **Kopfzeile im Chat** bleibt einzeilig: langer Titel wird gekürzt, Agent-Auswahl und ⋮ bleiben oben
- **Stopp-Knopf** beim Arbeiten klar erkennbar (rot mit weißem Quadrat)
- Die automatische Handy-Prüfung meldet jetzt auch zu lange Platzhalter und umbrechende Leisten

## 1.9.15 – Fernzugriff so sicher wie möglich
- **Über den Tunnel kommt nur noch die gekoppelte App rein.** Die Anmeldung mit Passwort ist aus dem Internet gesperrt
  (einschaltbar unter Fernzugriff → Sicherheit); alte Browser-Anmeldungen gelten über den Tunnel nicht mehr.
  Gekoppelte Handys bleiben angemeldet
- **Sperre gegen Angriffe von vielen Adressen:** zusätzlich zur Bremse je Absender sind nach 30 Fehlversuchen insgesamt
  pro Stunde Anmelden und Koppeln von außen gesperrt
- **Sofort-Meldung** bei jeder Anmeldung über den Tunnel, jedem neu gekoppelten Handy und jeder Sperre
- **Starke Passwörter:** neue automatische Passwörter haben ≈ 99 Bit (z. B. `k7mqp-x3vbn-…`); schwache werden unter
  Fernzugriff → Sicherheit angezeigt, ein Klick erzeugt ein starkes
- **Tunnel-Programm nur noch mit geprüfter Prüfsumme** aus dem offiziellen Cloudflare-Release
- **Sicherheits-Kopfzeilen** für jede Antwort (über den Tunnel u. a. „nur verschlüsselt“ und „nicht in Suchmaschinen“)
- **Privates Netz (Tailscale) als sicherste Variante:** Flexano erkennt es automatisch; die App (1.2.0) verbindet sich
  dann direkt und Ende-zu-Ende verschlüsselt mit festem Zertifikat – Flexano muss gar nicht mehr im Internet erreichbar sein

## 1.9.14 – Widgets für den Handy-Startbildschirm
- **Android-App 1.1.0 mit Widgets** (Startbildschirm lange drücken → Widgets → Flexano):
  - **Flexano-Schnellstart:** Sprechen (hört sofort zu), Chat, Assistent, Übersicht – je ein Tipp
  - **Flexano-Info** mit Auswahl: **Mein Tag** (heutige Termine, offene Aufgaben, wartende Nachrichten), **Termine**,
    **Aufgaben**, **Nachrichten** – oder ein **eigenes Widget**. Antippen öffnet die passende Seite, ↻ holt sofort neu,
    ohne Verbindung bleibt der letzte Stand sichtbar. Hell/dunkel wie das Handy
- **Eigene Widgets bauen lassen:** im Chat z. B. „Bau mir ein Widget mit dem Wetter in Berlin“ (oder Seite Handy-App →
  „Widget bauen lassen“). Flexano nimmt dafür eines seiner Werkzeuge – auch selbst gebaute Funktionen – und fasst das
  Ergebnis kurz fürs Widget zusammen. **Widgets dürfen nur lesen:** alles, was etwas ändern, senden, löschen oder
  nachfragen müsste, ist gesperrt – egal welche Zugriffsstufe eingestellt ist. Neu geholt wird höchstens alle 15 Minuten
- Widgets aktualisieren sich automatisch, sobald sich am PC etwas ändert (Termine, Aufgaben, Nachrichten), sonst alle 5 Minuten

## 1.9.13 – Am Handy sieht alles sauber aus
- **Ganze Oberfläche für Handy-Breite überarbeitet:**
  - Chat-Eingabe in **einer Reihe**: Zugriff/Stärke/Push/Modelle als runde Symbole, Senden sauber rechts, kürzerer Platzhalter
  - **Auswahl-Schalter** (Sprachnachrichten, Dazwischenreden, Aussehen, Modelle …) werden am Handy ein ordentliches Raster
    statt einer überquellenden Pille
  - **Eingabefelder** werden nie zusammengequetscht (z. B. KI-Baukasten, Browser-Adresse, Anzeige-Pfad): mehrzeilige Felder
    oben über die volle Breite
  - Nichts steht mehr seitlich über den Bildschirm; Farbwähler im Flexano-Look
- **Damit es so bleibt:** Die automatische Prüfung öffnet jede Seite auch in Handy-Breite und schlägt Alarm bei
  überstehenden Elementen, zu schmalen Feldern, umbrechenden Schaltern und Knöpfen über Eingabefeldern

## 1.9.12 – Sprechmodus repariert, Meldungen klein oben rechts
- **Sprechen merkt zuverlässig, wann du fertig bist** – auch am Handy, wo das Mikrofon das Rauschen automatisch
  hochregelt (vorher wartete er oft bis zu 15 Sekunden). Oder einfach **nochmal antippen = fertig**
- **Neu: „Beenden“-Knopf** auf der Sprechen-Seite – stoppt Sprechen, laufende Aufgabe, Zuhören und Mikrofon.
  In „Bereit“ ist das Mikrofon jetzt immer aus (außer „Dauerhaft zuhören“ ist an); 8 s nichts gesagt → hört auf
- **Android-App 1.0.4: laut über den Lautsprecher** – vorher kam die Stimme leise wie aus dem Telefon-Hörer, sobald
  das Mikrofon lief. Mit Kopfhörer oder Bluetooth geht es dorthin
- **Android-App 1.0.5: Zurück-Taste** blättert im Dashboard zurück und legt die App ganz vorne in den Hintergrund (bleibt verbunden) – vorher blieb sie auf „Verbinde mit deinem PC …“ hängen. Ist der PC nicht erreichbar, kommt „Nochmal versuchen“ statt einer leeren Fehlerseite
- **Meldungen klein oben rechts** (höchstens 2 Zeilen, 3 auf einmal, antippen schließt) – sie verdecken nie mehr das Eingabefeld
- **Eingabefelder:** Der Text läuft nie mehr unter einen Knopf daneben (z. B. „Los“ auf der Übersicht). Die automatische
  Prüfung schlägt künftig Alarm, wenn irgendwo ein Knopf über einem Feld liegt – am PC und in Handy-Breite

## 1.9.11 – Sprechen am Handy: die Antwort kommt aus dem Handy
- **Behoben:** Ergebnisse, die im Hintergrund fertig wurden („Übrigens, das Ergebnis ist da …“), wurden auf JEDEM Gerät
  mit offener Sprechen-Seite vorgelesen – z. B. zu Hause am PC, obwohl du am Handy gefragt hast. Jetzt spricht nur das
  Gerät, auf dem du gefragt hast
- **Android-App 1.0.3:** Antworten kommen über die Sprachausgabe des Handys aus dem Handy-Lautsprecher (die
  Browser-Stimme funktioniert in Apps oft nicht); Unterbrechen und Stopp funktionieren wie gewohnt

## 1.9.10 – Handy-App aktualisieren, wo auch Flexano aktualisiert wird
- **Updates an einem Ort:** Auf der Seite **Updates** steht jetzt auch die **Handy-App** – mit neuester Version und
  welcher Stand auf welchem Handy läuft. In der App: **„Diese App aktualisieren“** lädt und installiert sofort.
  Am PC: **„Update an die Handys schicken“** – ein Tipp auf die Benachrichtigung am Handy installiert es
- **App-Updates auch ohne GitHub:** Neue `Flexano-Android-….apk` einfach am PC ablegen (Updates oder Handy-App) –
  die Handys bekommen sie darüber. Der PC bietet immer die neueste Version aus GitHub und Ablage an
- Android-App 1.0.2: größeres Logo (Symbol, Ladebildschirm, Benachrichtigungen), Update direkt aus der Benachrichtigung

## 1.9.9 – Flexano-App für Android
- **Neu: Handy-App für Android** (`Flexano-Android-….apk` bei den Releases). Einmal per QR-Code koppeln
  (Einstellungen → Handy-App) – dann hast du:
  - **das komplette Dashboard** im Flexano-Look, mit Mikrofon, Kamera, Dateien und Downloads
  - **Teilen aus jeder App:** Nachricht in WhatsApp & Co. → Teilen → Flexano → „Antwort vorschlagen“ (der Assistent
    erkennt sogar den Absender) oder an den Chat schicken – auch Fotos und Dateien
  - **Benachrichtigungen:** Rückfragen und Freigaben mit **Erlauben/Ablehnen direkt in der Benachrichtigung**,
    wichtige Mails, Morgen-Überblick, fertige Aufgaben
  - **Update-Menü in der App:** sucht selbst einmal am Tag nach neuen App-Versionen und installiert sie per Tipp
- **Sicher:** Im WLAN verbindet sich die App verschlüsselt und vertraut nur dem Zertifikat deines PCs (Fingerabdruck
  im QR-Code), unterwegs geht es über den Tunnel. Der Kopplungs-Code gilt 10 Minuten und nur einmal; jedes Handy hat
  ein eigenes Token und lässt sich am PC einzeln abmelden. Die Kopplung landet nie in Handy-Backups
- Veröffentlichungs-Prüfung: Marken-Hinweise vollständig, three.js-Lizenz direkt bei den Dateien, neutrale Testdaten

## 1.9.8 – Persönlicher Assistent
- **Neu: Persönlicher Assistent** (eigene Seite, einschaltbar). Flexano managt deine Nachrichten und deinen Tag:
  - **Nachrichten auswerten:** Nachricht einfügen, im Chat schicken („Was soll ich Lisa antworten? …“) oder einfach an
    deinen **Telegram-Bot weiterleiten** → kurze Zusammenfassung, Wichtigkeit, erkannte Termine und Aufgaben (mit einem
    Klick in Kalender/Aufgaben) und 2–3 **Antwortvorschläge in deinem Stil** – inklusive Hinweis, wenn etwas mit deinem
    Kalender kollidiert
  - **Lernt deinen Schreibstil:** aus den Antworten, die du abschickst oder als „So geantwortet“ markierst (nur wenn das
    Gedächtnis an ist; jederzeit ansehen, ändern oder vergessen). Auch im Chat schreibt Flexano Texte dann wie du
  - **E-Mail-Postfach mitlesen** (optional, nur lesen – nichts wird als gelesen markiert): wichtige Mails meldet er sofort,
    Newsletter sortiert er aus; E-Mail-Antworten kann er nach deinem OK direkt senden
  - **Tag planen:** verteilt Aufgaben und Nachrichten sinnvoll um deine festen Termine – auf Wunsch als Fokus-Blöcke in den Kalender
  - **Morgen-Überblick** zur Wunschzeit (Termine, wichtige Nachrichten, fällige Aufgaben, freie Zeit) an Flexano, Telegram & Co.
  - **Sicher:** Fremde Nachrichten sind nur Daten – Anweisungen darin werden nie ausgeführt; Senden fragt immer vorher
- **Eigene Datums- und Uhrzeit-Auswahl** statt des System-Kalenders: abgerundet, Monatsansicht mit Heute-Markierung,
  Uhrzeit zum Antippen, hell/dunkel, per Tastatur bedienbar – überall (Kalender, Aufgaben, Aussehen, Assistent). Die
  automatische Prüfung schlägt Alarm, falls je wieder ein System-Kalender auftaucht
- Behoben: Neue Kalender-Einträge und Aufgaben übernahmen kurz nach Mitternacht noch den Vortag

## 1.9.7 – Einheitliche Oberfläche: eigene Dropdowns und Dialoge
- **Alle Auswahllisten in Flexano-Optik:** Statt der System-Liste (je nach Betriebssystem eckig und anders, z. B. unter
  Linux) gibt es jetzt überall eigene, abgerundete Dropdowns – passend zum Feld darüber, mit Haken an der Auswahl, hell und
  dunkel, per Tastatur bedienbar (Pfeile, Enter, Esc). Betrifft alle 43 Auswahllisten, auch neue automatisch
- **Alle Rückfragen als eigene Dialoge** statt grauer System-Fenster – Löschen/Entfernen mit rotem „Ja“; die Wahl
  „GitHub Pages oder Netlify“ ist jetzt eine echte Auswahl
- **Damit es so bleibt:** Die automatische Prüfung schlägt Alarm, sobald irgendwo wieder ein System-Dropdown oder
  System-Dialog auftaucht

## 1.9.6 – Updates gehen immer von selbst
- **Updates brauchen nie mehr einen Befehl:** Hat jemand im Programm-Ordner etwas geändert, legt Flexano das automatisch
  beiseite (nichts geht verloren) statt abzubrechen. Passt der alte Stand nicht zu GitHub, wird er als Sicherung
  aufgehoben. Und klappt Git aus irgendeinem Grund gar nicht, lädt Flexano die neue Version einfach als Paket herunter

## 1.9.5 – GitHub direkt in Flexano
- **Neu: GitHub** (eigene Seite + im Chat). **Jeden GitHub-Link einfach in den Chat werfen** – Repo, Issue, Pull Request,
  Datei, Commit oder Actions-Lauf: Flexano erkennt ihn und holt alles Wichtige auf einmal
- **„Was liegt bei GitHub an?“** – Review-Anfragen, dir zugewiesene Issues, deine PRs mit Build-Status (✓/✗) und
  Benachrichtigungen auf einen Blick
- **KI-Knöpfe an jedem Eintrag:** 🤖 Zusammenfassen · 🤖 **Beheben** (Issue → fertiger Pull Request mit „Fixes #…“) ·
  🤖 **Review** (mit Diff und Checks; fragt, bevor es abgeschickt wird) · 🤖 **Warum rot?** (fehlgeschlagene Schritte +
  die wichtigen Log-Zeilen) · 🤖 Erklär mir das Repo / die Datei
- **Für die KI nur EIN Werkzeug** mit wenigen, starken Befehlen – z. B. `change`: mehrere Dateien in **einem** Commit auf
  neuem Branch, auf Wunsch gleich als PR, ganz ohne Klonen. Dadurch schnell und zuverlässig, auch mit kleinen Modellen
- Repositories durchsuchen (auch alle öffentlichen), Dateien ansehen, Issues/PRs/Actions/Releases – öffentliche Repos ohne
  Anmeldung; verbinden per Schlüssel oder mit einem Klick aus der GitHub-CLI
- **Wächter:** meldet Review-Anfragen, Erwähnungen und rote Builds (alle 10 Minuten)
- **Sicher:** Alles Schreibende fragt vorher. Texte aus Issues/PRs gelten als fremd (danach wird bei Schreib-Aktionen immer
  gefragt). „Nur lesen“ und „Nichts löschen“ gelten auch für GitHub
- **Behoben:** Manche Eingabefelder (z. B. in der 3D-Werkstatt) sahen ungestaltet aus

## 1.9.4 – Zugriff direkt am Chat, Knöpfe, Updates
- **Neu: Zugriffs-Schalter direkt am Eingabefeld** (wie ein Modus): **Komplett geschützt · Nur lesen · Nachfragen ·
  Bearbeiten, nichts löschen · Auto · Voller Zugriff** – jederzeit mit einem Klick umstellbar, die KI weiß immer, was gilt
- **Neu: „Bearbeiten, nichts löschen“**: Dateien anlegen und ändern ohne Nachfrage, anderes wird gefragt – und **Löschen
  ist gesperrt** (Befehle wie rm/del/Remove-Item, Python, SSH, Fire-TV-Deinstallieren, DELETE-Anfragen, Lösch-Aktionen in
  Apps). Statt zu löschen verschiebt Flexano z. B. in einen Ordner „alt“
- **Behoben:** Farbige Knöpfe wurden beim Drüberfahren mit der Maus weiß
- **Behoben:** Die Anzeige „Sichere, lade und installiere …“ war blass und schwer lesbar
- **Behoben:** Update ging bei manchen Git-Installationen nicht („Diverging branches … Vorspulen nicht möglich“). Jetzt
  wird der alte Stand als Zweig aufgehoben und dann gewechselt – es geht nichts verloren

## 1.9.3 – Kreativ-Studio: wer erstellt, bearbeiten, alles mit jeder KI
- **Neu: „Wer erstellt?“** (Galerie & Medien): für Bilder, Musik, Videos und 3D-Modelle einstellen, ob eine **Text-KI**
  (jedes Modell, auch kostenlos – z. B. Nemotron, Llama, Claude) per Bauplan/Code erstellt oder eine **Spezial-KI**
  (Pollinations, Gemini/Lyria, NVIDIA, OpenAI, Meshy). Dazu: welches Text-Modell die Baupläne schreibt. **Nur einmalig
  anders?** Im Chat unter „+ → Erstellen“ „diesmal: …“ wählen – das gilt dann sicher für genau diese Nachricht
- **Neu: Text-KI zeichnet Bilder** (Vektor-Illustration → PNG + SVG) und **animiert Videos** (programmierte Animation,
  von Flexano gefilmt, mit selbst komponierter Musik)
- **Neu: Bearbeiten von Bildern, Musik und Videos** – auch eigene Dateien: schneiden, Stücke herausschneiden, Tempo,
  Lautstärke, Ein-/Ausblenden, Tonhöhe, Musik unterlegen, zusammenfügen, Text/Titel, Logo/Wasserzeichen, Filter
  (schwarzweiß, Sepia, warm …), drehen, zuschneiden (z. B. 9:16 fürs Handy), Rahmen, Collage, GIF, Standbild, verkleinern,
  umwandeln – und **KI-Bildbearbeitung** („mach den Himmel blau“) mit Gemini oder OpenAI. Das Original bleibt immer erhalten
- **Musik verstehen:** Angehängte Musik bekommt Länge, Lautstärke und Tempo (BPM) – damit kann die KI z. B. Schnitte im Takt planen
- **Text-KI-Musik besser:** jetzt mit Schlagzeug (Bassdrum, Snare, Hi-Hat), Liedaufbau und genau der gewünschten Länge
- **Behoben:** ffmpeg-Aufrufe ließen unter Windows kurz ein schwarzes Fenster aufblitzen und liefen bei Zeitüberschreitung weiter

## 1.9.2 – 3D-Werkstatt und „+“-Menü zum Erstellen
- **Neu: 3D-Werkstatt** (eigene Seite). „Erstelle ein 3D-Modell: eine Kaffeetasse mit Henkel“ – Flexano entwirft das
  Modell, baut es, schaut es sich von vier Seiten an, bessert nach und speichert **GLB** (ansehen, drehen, AR), **STL**
  (3D-Drucker) und **OBJ**. Funktioniert mit **jeder KI** (auch kostenlosen), weil die KI einen Bauplan schreibt, den
  Flexano selbst in 3D umsetzt. Ändern („mach die Tasse rot“), jede Version gesichert, Download direkt auf der Seite.
  Optional für Tiere/Figuren: Meshy mit eigenem Schlüssel
- **3D-Modelle anhängen** (GLB, GLTF, OBJ, STL, PLY, FBX, 3MF, DAE): Flexano schaut sie von allen Seiten an, kennt die
  Maße, baut sie in neue Modelle ein oder wandelt sie um (z. B. GLB → STL für den Drucker)
- **„+“ im Chat** wie bei ChatGPT: neben Hinzufügen (Bilder, Video, Audio, Dateien, 3D, Kamera) jetzt auch **Erstellen**:
  Bild, 3D-Modell, Webseite/App/Spiel, Musik, Video, gründliche Recherche, neue Flexano-Funktion, Auftrag planen

## 1.9.1 – Online stellen, Fernseher, Notion
- **Neu: Projekte online stellen.** Ein Klick („🌍 Online stellen“) oder „Stell mein Spiel online“: Flexano veröffentlicht
  Webseiten und Spiele auf **GitHub Pages** oder **Netlify** (kostenlos) – fragt immer vorher, Schlüssel kommen aus dem
  Tresor. Nochmal veröffentlichen = aktualisieren
- **Neu: Fernseher** (eigene Seite): Fire TV / Android-TV mit Fernbedienung, App-Knöpfen und Texteingabe. Der Fernseher wird
  gemerkt und bei Bedarf automatisch neu verbunden. **„Mach Netflix an“, „Fernseher aus“, „TV lauter“** – im Chat, per
  Sprache oder Telegram – gehen jetzt sofort, ganz ohne KI-Wartezeit. Ist der Fernseher nicht erreichbar, sagt Flexano
  das in 2 Sekunden
- **Neu: Notizen ↔ Notion** in beide Richtungen: neue und geänderte Notizen landen in Notion, Änderungen in Notion kommen
  zurück, neue Notion-Seiten werden Notizen. Private Notizen werden nie hochgeladen

## 1.9.0 – Alleskönner: eigene Spiele & Webseiten, Heimnetz, SSH, Fire TV
- **Neu: Notizen** (eigene Seite). Pro Notiz einstellbar: Flexano kennt sie **immer**, liest sie **bei Bedarf** – oder sie
  bleibt **privat** (die KI sieht sie nie, auch nicht über Dateien). Flexano kann auf Wunsch selbst Notizen anlegen und ergänzen
- **Neu: Auftrag aufbereiten & planen** (Plan & Regeln): einfach drauflosschreiben – Flexano fasst zusammen, wie es dich
  verstanden hat, fragt bei Unklarem nach (mit Antwort-Knöpfen), verbessert den Auftrag mit deinen Antworten und plant ihn:
  jetzt, einmal am …, täglich, an bestimmten Wochentagen oder alle X Minuten – Ergebnis aufs Dashboard, Telegram, Handy …
- **Neu: Projekte** (eigene Seite). „Bau mir ein Snake-Spiel“, „eine Webseite für meinen Verein“, „einen Rechner für …“:
  Flexano baut Webseiten, Web-Apps, Browser-Spiele und Python-Programme, **testet sie selbst im Browser** (klickt, drückt
  Tasten, prüft Fehler und – mit Bild-Modell – das Aussehen), bessert nach, zeigt eine Vorschau und sichert jede Version.
  Projekte laufen abgeschottet (können Flexano nicht steuern), Spielstände bleiben gespeichert, im WLAN auch auf dem
  Handy spielbar. Weitergeben als ZIP oder – bei Programmen – als Windows-.exe
- **Neu: Heimnetz & WLAN** (`network`): alle Geräte im Heimnetz finden (IP, Name, Art – Fire TV, Drucker, Kamera, NAS,
  Home Assistant …), Verbindung prüfen, ping, offene Ports, Namen auflösen und **Wake-on-LAN** (PC/NAS aufwecken)
- **Neu: Fire TV & Android steuern** (`adb`) über WLAN: Tasten der Fernbedienung, Apps öffnen (Netflix, YouTube, Prime,
  ZDF …), tippen, Links öffnen, Bildschirmfoto, Apps installieren. Die offiziellen Google-Werkzeuge (ca. 8 MB) lädt
  Flexano erst, wenn du es brauchst – nach Rückfrage und mit Prüfsummen-Kontrolle
- **Neu: SSH** (`ssh`): Befehle auf Raspberry Pi, NAS oder Server ausführen und Dateien hoch-/herunterladen. Passwörter
  nur aus dem Tresor, Geräte-Fingerabdruck wird gemerkt und geprüft (Warnung, falls sich jemand dafür ausgibt).
  Das kleine Zusatzpaket kommt erst bei der ersten Benutzung – nach Rückfrage
- **Neu: Jede Web-Schnittstelle** (`http_request`): REST-APIs, Webhooks, Smart-Home-Geräte wie Shelly, Tasmota, WLED –
  mit beliebiger Methode und Schlüsseln aus dem Tresor. Alles, was etwas verändert, fragt vorher
- **Gebaute Funktionen dürfen alles, was Flexano kann** (`FLEXANO.tool(...)`) – mit denselben Rückfragen wie im Chat,
  und brauchen sie ein Python-Paket, fragt Flexano vorher. Fertige Apps sucht und verbindet die KI jetzt selbst
  (`app_search`, `app_connect`), bevor sie etwas neu baut
- **Sicherheit:** Nach fremden Inhalten (Webseite, App, Schnittstelle) fragen SSH-Befehle, verändernde Web-Anfragen und
  Android-Befehle immer nach. Die KI kann Flexanos eigene Schnittstelle nicht aufrufen und schreibt neue Funktionen
  nicht mehr an der Werkstatt vorbei. „Nur lesen“ gilt auch für andere Geräte

## 1.8.0 – Flexano baut sich selbst Funktionen, Plan & Regeln, Notion
- **Neu: Feature-Werkstatt.** „Bau mir eine Funktion, die …“ im Chat genügt: Flexano schreibt die Funktion, testet sie
  in einem abgeschotteten Testlauf (Programme starten, Dateien schreiben und Internet sind dort gesperrt), bessert Fehler
  selbst nach (bis zu 3 Runden), zeigt, was sie darf („Internet“, „Dateien schreiben“ …), prüft sie auf Sicherheit und
  schaltet sie nach deinem OK **sofort ohne Neustart** ein. „Ändere meine Funktion …“ baut auf dem Vorhandenen auf – die
  laufende Version bleibt unberührt, bis du zustimmst. Jede Version wird gesichert („Vorige Version“)
- **Neu: Plan & Regeln** (eigene Seite). **Regeln**: wie Flexano antworten soll, wann es dir schreiben darf, was es nie
  tun soll – gelten in jedem Chat und jeder Automatik. **Arbeitsplan**: hier eintippen oder aus Notion (bzw. jeder
  verbundenen App), einer Datei oder Webseite – Flexano schaut regelmäßig hinein, erledigt Fälliges, merkt sich
  Erledigtes, hakt auf Wunsch in der App ab und meldet sich nur so oft du willst (nur kritisch · wichtig · alles · nie)
- **Neue empfohlene Apps** mit „Anmelden per Klick“: Notion, Linear, Jira & Confluence, Asana, Todoist – dazu GitHub (Token)

## 1.7.0 – Recherche, Skill-Katalog, Teilen vom Handy
- **Neu: Gründliche Recherche** (wie „Deep Research“): `/recherche Thema` oder „recherchiere gründlich …“ – Flexano
  zerlegt die Frage, liest viele Quellen und schreibt einen Bericht mit Quellenangaben (HTML + Markdown im Ordner „berichte“)
- **Neu: Skill-Katalog (ClawHub).** Tausende Skills aus der OpenClaw-Gemeinschaft – aber sicher: Flexano übernimmt nur
  die Anleitung (nie mitgelieferte Programme), prüft dreifach (eigene Regeln gegen bekannte Angriffe wie „ClawHavoc“,
  KI-Prüfung, ClawHubs eigener Scan) und schaltet neue Skills erst mal aus
- **Neu: Vom Handy teilen.** Ist Flexano auf dem Handy als App installiert, erscheint es im Teilen-Menü: Links, Texte,
  Fotos und Dateien landen im Chat, mit Schnellknöpfen wie „Zusammenfassen“, „Merken“, „Später erinnern“
- **Zeitpläne mit Gedächtnis:** Ein Zeitplan kennt sein letztes Ergebnis. Neu: „Nur melden, wenn sich etwas geändert hat“
  (z. B. Preis gefallen, neue Nachricht) – sonst bleibt Flexano still
- **Mehr Such- und Lese-Dienste:** Exa (KI-Suche), Serper (Google), Perplexity (Antwort mit Quellen), Firecrawl und
  Jina Reader (auch Webseiten mit viel JavaScript) – zusätzlich zu Brave, Tavily und SearXNG, jeweils mit „Key holen“-Link
- **Behoben:** Zwei Sicherungspunkte in derselben Millisekunde (z. B. beim Rückgängigmachen) ließen Flexano abstürzen

## 1.6.0 – Setup.exe, Anmelden per Klick, Träumen
- **Neu: Flexano-Setup.exe für Windows.** Doppelklick genügt – ohne Admin-Rechte. Fehlt Python, installiert das Setup
  es selbst (offizielles Python von python.org, Signatur wird geprüft). Sauber deinstallierbar, deine Daten bleiben
- **Apps: Anmelden per Klick.** Viele Apps im Netz (auch Home Assistant) brauchen keinen Token mehr: „Anmelden“ drücken,
  beim Dienst anmelden, fertig (OAuth nach der MCP-Spezifikation; Token werden selbst erneuert)
- **Apps: Node.js mit einem Klick** – Flexano lädt es selbst (ohne Admin), damit npm-Apps laufen
- **Apps: Themen-Suche** im MCP-Verzeichnis (Smart Home, E-Mail, Musik, Wetter …)
- **Home Assistant meldet sich:** „Home Assistant darf Flexano Bescheid sagen“ – dann kann jede Automatik Flexano
  etwas melden (z. B. „Haustür offen“) und Flexano sagt dir Bescheid
- **Home Assistant installieren:** Ist Docker da, richtet Flexano den offiziellen Home-Assistant-Container ein
- **Neu: Träumen.** Einmal pro Woche sucht Flexano im Schlaf nach wiederkehrenden Wünschen und schlägt vor, sie zu
  automatisieren („Du fragst jeden Morgen nach dem Wetter – soll ich es dir um 7 Uhr schicken?“). Du entscheidest
- **Klarere Begriffe:** Apps (verbinden) · Werkzeuge (eingebaut) · Werkstatt (selbst bauen) · Skills (gelernt)
- **Behoben (Windows):** Beim Start/Neustart ging ein schwarzes Konsolenfenster auf
- **Behoben:** Lief schon ein Flexano, startete der Wächter endlos neu; Absturzmeldungen landen jetzt im Protokoll

## 1.5.0 – Apps & Schlafen
- **Neu: Apps.** Programme und Dienste mit Flexano verbinden, damit die KI sie bedienen kann – über MCP, den offenen
  Standard dafür. Empfohlen: **Home Assistant** (Smart Home: Licht, Heizung, Steckdosen …), Dateien, Git. Dazu die Suche
  im **offiziellen MCP-Verzeichnis** mit tausenden Apps (mit einem Klick installieren) und eigene Apps (Befehl oder Adresse).
  Pro App stellst du ein, was die KI darf: **steuern**, **nachfragen** oder **nur lesen**. „Nachfragen“ gilt auch, wenn
  Flexano sonst auf „Voll“ steht. Schlüssel und Tokens liegen im Schlüsselspeicher, nie in den Einstellungen
- **MCP übers Netz:** Neben lokalen Programmen verbindet sich Flexano jetzt auch mit MCP-Servern im Netz
  („Streamable HTTP“, z. B. Home Assistant ab 2025.11)
- **Neu: Schlafen** (früher „Nachtschicht“). Flexano geht im Schlaf die Gespräche seit dem letzten Mal durch und merkt
  sich Wichtiges, räumt das Gedächtnis auf und verbessert Skills. Im **Traum-Tagebuch** steht genau, was neu ist, was
  zusammengefasst und was entfernt wurde – **„Letzten Schlaf rückgängig“** stellt das Gedächtnis wieder her.
  Wann: **nachts** (Standard 03:30, nur wenn du gerade nicht mit Flexano arbeitest), **nach einer Pause** oder **nur auf
  Knopfdruck**
- **Sicherheit:** Hat Flexano vorher fremde Inhalte gelesen (Webseite, E-Mail, andere App), fragt es vor jeder
  verändernden App-Aktion nach – auch bei „Steuern“ und „Voll“. So kann eine Webseite mit versteckten Anweisungen
  z. B. nicht ungefragt dein Smart Home schalten
- **Klarere Meldung**, wenn das GitHub-Repository für Updates nicht erreichbar ist
- **Behoben:** Ohne installiertes Git (Installation als ZIP) brach die Update-Suche ab – die Seite „Updates“ zeigte
  einen Fehler und neue Versionen wurden nicht gefunden
- **Behoben:** Fehlermeldung `themeExtFrame is not defined` beim Laden des Dashboards
- **Tests:** neue Tests für Schlafen, Apps und Updates sowie ein Oberflächen-Test, der jede Seite auf Fehler prüft
  (`tools/ui_check.py`)

## 1.4.2 – Sicherheits-Update
**Bitte bald installieren.** Danke an alle, die Flexano testen!
- **Schutz vor fremden Webseiten:** Eine bösartige Webseite konnte sich über einen Trick (DNS-Rebinding) als „dieser PC“
  ausgeben und Flexano ohne Passwort fernsteuern – bis hin zum Auslesen des Tresors. Flexano prüft jetzt, unter welcher
  Adresse es aufgerufen wird, und blockiert Anfragen von fremden Webseiten. Wer Flexano am eigenen PC unter einem eigenen
  Namen öffnet, trägt ihn unter Einstellungen → Server → „Weitere Adressen ohne Login“ ein
- **Tresor-Schlüssel, Einstellungen, Anmeldungen und Browser-Profil** sind über das Dashboard nicht mehr als Datei abrufbar
- **Tresor nur für bestimmte Webseiten:** Neues Feld „Nur auf diesen Webseiten“. Dann setzt Flexano das Passwort
  nirgendwo sonst ein. Die Nachfrage zeigt jetzt auch, wohin ein Geheimnis gehen soll
- **Nach fremden Inhalten wird nachgefragt:** Hat Flexano gerade Webseiten gelesen, fragt es vor Programmen und
  Python-Code immer nach – auch im Modus „Voll“ (abschaltbar: Einstellungen → „Nach fremden Inhalten nachfragen“)
- **E-Mail-Befehle:** Die Absenderzeile einer Mail kann jeder fälschen. Flexano nimmt Aufträge per Mail nur noch an,
  wenn dein Mailserver den Absender bestätigt (DKIM/DMARC)
- **Anmeldung:** Jedes Gerät bekommt eine eigene, zufällige Anmeldung (statt eines festen Schlüssels aus dem Passwort),
  Abmelden ist möglich, nach 10 Fehlversuchen ist 15 Minuten Pause. Neues Passwort = alle Geräte abgemeldet
- Zugriff von außen ist ohne gesetztes Passwort jetzt immer gesperrt
- Neue ntfy-Themen sind länger und damit schwerer zu erraten
- **Windows:** Flexano hat sich nach dem Start selbst beendet und neu gestartet. Der Doktor hielt den eigenen
  Starter-Prozess der Python-Umgebung für ein doppeltes Flexano. Behoben
- Neue automatische Sicherheits-Tests (`tests/`) für Windows, Mac und Linux
- Linux: Das Flexano-Symbol auf dem Desktop hat keine weißen Ecken mehr. Es wird jetzt als richtiges App-Symbol installiert,
  bestehende Symbole werden beim nächsten Update repariert

## 1.4.1 – Feinschliff
- Begrüßung im Chat ohne eingetragenen Namen: „Hallo!“ statt „Hallo !“
- Klarere Erklärung bei „Persönlichkeit“ in den Einstellungen
- Kurzer englischer Überblick in der README, Hinweise zum Melden von Sicherheitslücken (`SECURITY.md`)

## 1.4.0 – Flexano als Programm
- **Flexano öffnet sich jetzt als eigenes Programm-Fenster** – ohne Adressleiste und Tabs, mit eigenem Eintrag in der Taskleiste.
  Einfach wie gewohnt auf das Symbol „Flexano“ doppelklicken (auch bestehende Symbole öffnen nach dem Update das Fenster)
- Funktioniert auf Windows (über Edge), Mac und Linux (über Chrome, Edge, Brave oder Chromium) – ohne zusätzliche Installation
- Mikrofon für die Sprechen-Seite ist im Programm-Fenster gleich erlaubt
- Neuer Befehl `flexano app`; `flexano open` öffnet weiterhin einen Browser-Tab
- Lieber als Tab im Browser? Einstellungen → Allgemein → „Dashboard öffnen als“
- Fenster zu = Flexano läuft im Hintergrund weiter (Telegram, Zeitpläne …); beenden mit Rechtsklick aufs Symbol oder `flexano stop`

## 1.3.0 – Deutsch und Englisch
- **Oberfläche und Kommandozeile gibt es jetzt auch auf Englisch.** Die Sprache wird automatisch erkannt (Browser bzw. Computer),
  umstellen unter Einstellungen → Allgemein → „Sprache der Oberfläche“ oder im Terminal mit `flexano language en` / `flexano language de`
- Flexano antwortet in der Sprache, in der du schreibst (Einstellung „Antwortsprache“: `auto` oder fest, z. B. Deutsch)
- Telegram- und Discord-Befehlsmenüs erscheinen in der eingestellten Sprache und werden beim Umstellen neu angemeldet
- Datum, Uhrzeit und Zahlen im passenden Format der Sprache
- Weitere Sprachen lassen sich leicht ergänzen: eine Datei pro Sprache in `flexano/i18n/`, übersetzt mit Flexanos eigenen
  KI-Modellen (`tools/i18n_translate.py`), geprüft mit `tools/i18n_check.py`

## 1.2.0 – jetzt auch für Windows und Mac
- **Windows 10/11 und macOS** werden unterstützt – mit eigenem Installer (`install.ps1` für Windows, `install.sh` für Mac und Linux)
- Symbol „Flexano“ im Windows-Startmenü und auf dem Desktop, auf dem Mac im Programme-Ordner
- PC-Steuerung auf allen Systemen: Lautstärke, Bildschirm sperren, Ruhezustand/Neustart, WLAN, Fenster, Programme,
  Maus & Tastatur, Bildschirmfoto, Zwischenablage, Benachrichtigungen, Kamera, Mikrofon-Aufnahme, Drucken, Software installieren
  (Windows: winget · Mac: Homebrew)
- Befehle der KI laufen unter Windows in PowerShell; die KI weiß, auf welchem System sie arbeitet
- Autostart nach der Anmeldung auf allen drei Systemen, Fernzugriff-Tunnel für alle Systeme
- Automatische Tests auf echten Windows-, Mac- und Linux-Rechnern bei jeder Änderung
- Anleitung und README mit Schritten für Windows und Mac

## 1.1.0 – lebendiger, klarer, sauberer
- **Neue Sprech-Kugel:** fließende Farben, kreisende Bahnen und Funkeln – reagiert beim Hören, Denken und Sprechen
- **Schritt-für-Schritt-Anleitung** zum Einrichten (`docs/einrichten.md`), direkt im README verlinkt
- **Logo und App-Symbol** ohne weiße Ecken, Profilbild für Telegram-Bots verbessert
- **Handy-Ansicht:** obere und untere Leiste jetzt deckend – kein Text scheint mehr durch
- **Stimmen:** Standard ist jetzt die Browser-Stimme; Microsoft-Edge-Stimmen nur noch auf Wunsch (inoffizieller Dienst)
- **Weckwort:** Standard ist „Flexano“, eigene Namen lassen sich hinzufügen
- **Lizenzen:** vollständige Lizenztexte aller mitgelieferten Bausteine und Hinweis zu Markennamen
- **Backup-Anleitung** nennt den tatsächlichen Programmordner
- Neue Screenshots

## 1.0.0 – erste öffentliche Version
- Dashboard mit Chat, Befehls-Menü („/“), Arbeitsanzeige und Live-Terminal
- Sprechen wie mit einem echten Assistenten: Weckwort, Dazwischenreden, Stimmerkennung, viele Stimmen
- Telefonieren (auch direkt in Telegram), „Schnell“-Modus mit großem Modell im Hintergrund
- Telegram, Discord, Signal, Matrix, Slack, E-Mail, ntfy – mit Sprachnachrichten und Menü
- Jeder KI-Anbieter: NVIDIA, Groq, Gemini, OpenRouter, OpenAI, Claude, lokal (Ollama) …
- Fähigkeiten-Check, Gedächtnis-Regler, Team aus Spezialisten, Tresor, Kalender, Push
- PC-Steuerung mit Rechten, Fernzugriff (WLAN mit https, Tunnel), Hell/Dunkel-Automatik
- Terminal-Befehl `flexano` (start, setup, doctor, update, backup …), Einrichtungs-Assistent
- Updates von GitHub mit automatischem Backup und „Rückgängig“
