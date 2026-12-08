# Lastmanager (Peak Shaving für Home Assistant)

Hält den 15-Minuten-Mittelwert des Netzbezugs unter einer Grenze (Standard 10 kW),
indem Verbraucher nach einer Prioritätenliste gedrosselt, abgeschaltet oder am Start
gehindert werden. Version 0.1.0, getestet in Simulation und mit Home Assistant 2026.12.1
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

## Erweiterungen (noch nicht enthalten)
- **Batteriespeicher (6 kW, 20 kWh):** eigener Gerätetyp „Quelle“ in `core.py` mit eigener
  Priorität in `steps()`: Entladeleistung = Defizit, begrenzt auf 6 kW, mit
  Reserve-Ladestand für den Backup-Betrieb.
- kWh-Zählerstand des Smartmeters zur genaueren Fensterberechnung.

## Entwicklung
`core.py` enthält die gesamte Regellogik ohne Home Assistant. Tests: `pytest tests`.
