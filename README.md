# Lastmanager (Peak Shaving für Home Assistant)

Hält den 15-Minuten-Mittelwert des Netzbezugs unter einer Grenze (Standard 10 kW),
indem Verbraucher nach einer Prioritätenliste gedrosselt, abgeschaltet oder am Start
gehindert werden. Version 0.4.0, getestet in Simulation und mit Home Assistant 2026.12.1
mit Platzhalter-Entitäten, **noch nicht mit echter Hardware**.

## Voraussetzung
Ein Sensor mit der **aktuellen** Netzbezugsleistung (W oder kW), der sich alle paar
Sekunden meldet (Smartmeter-Kundenschnittstelle, Wechselrichter, Shelly 3EM o. ä.).
Die 15-Minuten-Werte aus dem Netzbetreiber-Portal reichen nicht.

## Installation
- Manuell: Ordner `custom_components/lastmanager` nach `config/custom_components/` kopieren.
- HACS: Inhalt dieses Pakets in ein eigenes GitHub-Repository legen und dieses in HACS als
  benutzerdefiniertes Repository (Typ Integration) hinzufügen. Vorher in `manifest.json`
  `DEIN-NAME` ersetzen.

Danach Home Assistant neu starten, dann *Einstellungen → Geräte & Dienste →
Integration hinzufügen → Lastmanager*. Geräte fügst du auf der Integrationsseite hinzu.

## Vorschlag für deine Geräte
| Gerät | Typ | Priorität | Werte |
|---|---|---|---|
| goE Wallbox | regelbar | 10, Abschalten 30 | 6–16 A, Phasen prüfen |
| Auto 2 | Ein/Aus | 20 | 2300 W (10 A, 1-phasig angenommen) |
| Wäschetrockner | Haushaltsgerät | 40 | 700 W |
| Waschmaschine | Haushaltsgerät | 50 | 2000 W |
| Geschirrspüler | Haushaltsgerät | 60 | 2000 W |

Kleine Zahl = wird zuerst geopfert. Ergebnis: erst goE drosseln, dann Auto 2 aus, dann goE aus.

## Testmodus
Nach der Installation ist der **Testmodus an**: Es wird nichts geschaltet, nur
protokolliert (Sensor *Status*, Attribut `letzte_aktion`, Ereignis `lastmanager_action`).
Ein paar Tage beobachten, dann ausschalten.

## Regelverhalten
- Das Fenster läuft synchron zur Uhr (:00, :15, :30, :45). Aus der schon bezogenen Energie
  wird berechnet, wie viel Leistung für den Rest noch erlaubt ist.
- Ziel = Grenze minus Sicherheitsabstand (10 − 0,5 = 9,5 kW).
- Nach jeder Aktion 30 s warten; zurückgenommen wird erst nach 60 s Ruhe, einen Schritt
  nach dem anderen, Wichtigstes zuerst. Wartet ein wichtigeres Gerät auf Leistung,
  wird kein unwichtigeres vorgezogen.
- Die Wallbox startet nach einer Abschaltung immer mit Minimalstrom.
- Haushaltsgeräte werden nur gesperrt, wenn sie 10 min unter 5 W liegen **und** auch die
  weniger wichtigen Verbraucher nicht genug Platz machen könnten.
- Fehlt die Netzmessung länger als eine Minute (bzw. kommt 2 min nichts), gehen regelbare
  Verbraucher auf Minimum.
- Manuell Eingeschaltetes wird als Übersteuerung behandelt (kann bei Bedarf erneut
  geregelt werden). Selbst Ausgeschaltetes schaltet der Regler nie ein.

## Vor dem Scharfschalten prüfen
- **goE:** Je nach go-e-Integration ist Ein/Aus ein Schalter oder eine `select`-Entität
  (Ladefreigabe, `frc`). Bei `select` die exakten Optionswerte aus
  *Entwicklerwerkzeuge → Zustände* in „Option für AUS/EIN“ eintragen.
- **Auto 2:** Prüfen, ob das Auto nach einer Stromunterbrechung von selbst weiterlädt und
  ob der Schalter für häufiges Schalten unter Last (2,3 kW) ausgelegt ist. Ein
  Leitungsschutzschalter ist dafür normalerweise nicht gedacht; ein Schütz ist besser.
- **Haushaltsgeräte:** Programme mit langer Pause oder Startzeitvorwahl brauchen wenig
  Strom und könnten als Leerlauf gelten. Dann Leerlaufzeit erhöhen. Ist die Steckdose
  gesperrt, muss man das Gerät nach der Freigabe meist selbst starten.
- Fällt Home Assistant aus, bleiben abgeschaltete Geräte aus.
- Das ist Kostenoptimierung, **kein** Überlastschutz für den Hausanschluss.

## Batteriespeicher (ab 0.2.0)
Auf der Integrationsseite *Batteriespeicher hinzufügen*, danach den Schalter
**Batterie nutzen** einschalten (anfangs aus).

**Verhalten**
- Reihenfolge über die Priorität. Mit 25 (Vorschlag): erst goE drosseln (10) und Auto 2
  aus (20), dann Batterie, erst danach goE ganz aus (30). Mit 1 greift sie als Erstes ein.
- Verbraucher mit höherer Zahl als die Batterie werden auch wieder eingeschaltet, wenn es
  nur mit Batterieunterstützung passt.
- Läuft Netzladen, wird es zuerst gestoppt. Nie Netzladen und Entladen gleichzeitig.
- Entladestrom nur so hoch wie nötig, höchstens min(max. Strom, max. Leistung / Spannung).
- Am Mindest-SoC sofort Schluss, weiter erst 3 % darüber.
- Vor dem Eingriff werden alle veränderten Einstellungen gesichert und danach
  zurückgestellt, auch beim Neuladen und beim Herunterfahren von Home Assistant.

**Wechselrichter-Einstellungen (Schritte 2 und 3)**
Schritt 2: Du wählst, welche Entitäten der Lastmanager ändern darf (leer = nie anfassen).
Schritt 3: Für jede wählst du den Wert **aus einer Liste, die direkt von der Entität
kommt** (bei Schaltern Ein/Aus). Nichts muss getippt werden. Aus dem Haus nicht
benötigte Entitäten (max. Lade-/Netzladestrom) lässt du weg.

**Wie die Werte gesetzt werden (Abhängigkeiten)**
- Feste Reihenfolge: zuerst Entladestrom begrenzen, dann Solar-/Ausgangs-Priorität, dann
  PV-Lader, dann Entlade-Freigaben, zuletzt Netzeinspeisung. So setzt eine Prioritätsänderung
  die Freigaben nicht hinterher zurück.
- Nach **jeder** Änderung wartet der Lastmanager bis zu 30 s, bis die Entität den neuen Wert
  zeigt (der Wechselrichter bestätigt oft erst nach Sekunden).
- Danach werden **alle** Werte noch einmal geprüft und bei Abweichung erneut gesetzt, bis ein
  Durchlauf nichts mehr ändert (höchstens 4 Durchläufe). Setzt eine Einstellung eine andere
  zurück, wird das also repariert.
- Während die Batterie eingreift, wird das jede Minute kontrolliert (es wird nur geschrieben,
  was abweicht).
- Klappt etwas nicht, schaltet der Lastmanager „Batterie nutzen“ ab, stellt alles zurück und
  schickt eine Nachricht. Gelingt auch das Zurückstellen nicht, versucht er es jede Minute
  erneut und meldet es.
- Zurückgestellt wird in umgekehrter Wichtigkeit: Prioritäten und Freigaben zuerst, die
  Strombegrenzung zuletzt, ebenfalls mit Bestätigung und Prüfung.

**Unbedingt prüfen**
- Welche Kombination bei deinem Wechselrichter wirklich die Hauslast deckt. Versorgt er
  Lasten am Netzeingang nur mit aktivierter Einspeisung, muss diese beim Peak Shaving an
  sein. Das mit deinem Netzbetreibervertrag abgleichen.
- Ob er `max discharge current` in diesem Modus einhält.
- Eigene Abschaltgrenze (SoC/Spannung) im Wechselrichter bzw. BMS setzen: Stürzt Home
  Assistant während der Entladung ab, wird erst beim nächsten Start zurückgestellt.
- Während des Eingriffs ist der Entladestrom begrenzt. Das gilt dann auch bei einem
  Stromausfall, bis der Regler zurückstellt (Netzmessung fehlt: nach rund 1-3 Minuten,
  sofern Home Assistant weiterläuft).
- Manche Wechselrichter speichern Einstellungen im Flash. Häufiges Schreiben vermeiden
  (Schrittweite und Mindestdauer eher größer wählen).

## Netzausfall (ab 0.3.0)
In den Einstellungen der Integration (Neu konfigurieren) den Betriebsmodus des
Wechselrichters wählen und den Wert bei vorhandenem Netz eintragen (z. B. `Hybrid`).
Jeder andere Wert gilt als Netzausfall; ist die Entität nicht verfügbar, bleibt der
bisherige Zustand.

- Nach 10 s (einstellbar): Geräte mit „Bei Netzausfall abschalten“ (Standard bei
  regelbaren und Ein/Aus-Verbrauchern) gehen aus, Batterie-Eingriff und Startsperren der
  Haushaltsgeräte werden zurückgenommen, das Peak Shaving pausiert. Status: `Netzausfall`.
- Ist das Netz 5 min (einstellbar) stabil zurück, wird ein Gerät nach dem anderen
  freigegeben, wichtigstes zuerst, Abstand 5 min (einstellbar). Danach regelt wieder alles
  normal. Die Wallbox startet mit dem Mindeststrom.
- Optional: Benachrichtigungsdienst, z. B. `notify.mobile_app_iphone_55`.
- Wird ein Gerät in der Zwischenzeit von Hand eingeschaltet, wird es nicht mehr angefasst.
- Im Testmodus wird nur protokolliert.

**go-e Wallbox:** Bei der Ein/Aus-Entität (`select`, Name mit `frc`) als „Text für AUS“
`dont_charge` und als „Text für EIN“ `neutral` eintragen (wie in deiner bisherigen
Automation). Diese Felder sind nur für Auswahl-Entitäten, bei normalen Schaltern bleiben sie
ohne Wirkung. Haushaltsgeräte werden bei Netzausfall nicht abgeschaltet (nur ihre Sperre
wird aufgehoben), darum haben sie dort keine Einstellung.

## Benachrichtigungen (ab 0.7.0)

In den Grundeinstellungen wählst du unter **„Benachrichtigen auf"** ein oder
mehrere Geräte (z. B. `notify.mobile_app_iphone_55`, jedes Handy mit der
Companion-App hat einen solchen Dienst). Der **Detailgrad** bestimmt, was
ankommt: *Nur Fehler*, *Wichtiges* (Standard: auch Netzausfall und
Abschaltungen), *Alle Aktionen* oder *Alles* (auch Testbetrieb und
Statuswechsel). Mit der Taste **„Testnachricht senden"** beim Gerät
Lastmanager prüfst du, ob die Meldung ankommt. Eine bisher eingetragene
einzelne Adresse wird weiter verwendet, bis du die Einstellung speicherst.

## Wärmepumpen: Sollwert bei Netzausfall (ab 0.6.0)

Unter „Hinzufügen" gibt es den Typ **Wärmepumpe (Sollwert bei Netzausfall)**,
für die Heizung (number-Entität der Parallelverschiebung) und die Klimaanlage
(climate-Entität). Im Normalbetrieb ändert der Lastmanager hier **nichts**,
es gibt keinen Komfortverlust. Bei Netzausfall merkt er sich den aktuellen
Wert, setzt den von dir festgelegten Ausfallwert (z. B. Parallelverschiebung −3
oder Klima-Soll 27 °C) und stellt den alten Wert nach der Netzrückkehr
gestaffelt wieder her. Optional kannst du einen Leistungssensor angeben,
der auf der Karte angezeigt wird. Voraussetzung ist die Netzausfall-Erkennung in den
Grundeinstellungen.

## Dashboard-Karte (ab 0.5.0)

Die Integration bringt eine eigene Lovelace-Karte mit. Sie wird automatisch
im Frontend registriert, ein Eintrag unter „Ressourcen" ist **nicht** nötig.
Nach dem Update Home Assistant neu starten und den Browser hart neu laden
(Strg+F5, in der App: Cache leeren).

Karte hinzufügen: Dashboard bearbeiten → Karte hinzufügen → „Manuell":

```yaml
type: custom:lastmanager-card
layout: cockpit      # cockpit | timeline | compact
```

| Layout | Gedacht für |
|---|---|
| `cockpit` | Vollbild-Übersicht: Tacho, Verlauf der letzten Stunde, Geräte, „Als Nächstes", letzte Aktionen, Viertelstunden-Spitzen |
| `timeline` | Zeitstrahl: unten die vergangenen Aktionen, oben mit Countdown, was als Nächstes geplant ist |
| `compact` | Eine schmale Karte: Status, Auslastungsbalken, Geräte-Chips, nächster Schritt, letzte Aktion |

Optionen: `title` (Überschrift) und `entity` (nur nötig, falls die Karte den
Sensor „Dashboard-Daten" nicht selbst findet).

Die Karte zeigt auch Pausen (Regelung aus, Testbetrieb, Netzausfall, Batterie
aus) und geplante Abläufe: Ende der Viertelstunde, frühestes Wiedereinschalten
abgeschalteter Geräte, Hochregeln gedrosselter Geräte, Ende des
Netzausfall-Modus, nächste Prüfung der Wechselrichter-Einstellungen.

## Entwicklung
`core.py` enthält die gesamte Regellogik ohne Home Assistant. Tests: `pytest tests`.
