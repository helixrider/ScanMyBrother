# ScanMyBrother

Michael Massoth, [helixrider.de](https://helixrider.de)

Netzwerk-Scan für den Brother DCP-7045N unter macOS, ohne Brother-Treiber.
Eine kleine Mac-App zeigt die Oberfläche in einem eigenen Fenster. Protokoll, Bilder
und Oberfläche stecken in einem Python-Skript. Die App bringt ihr eigenes Python mit.

Am Gerät gelaufen: ganze Fläche in Farbe (100 dpi), Teststreifen in Farbe (100 und
600 dpi), Graustufen (100 dpi) und Schwarz-Weiß (100 und 300 dpi), dazu der Blatteinzug.

## App bauen

Nur zum Bauen nötig: Apples Befehlszeilenwerkzeuge (`xcode-select --install`) oder Xcode
und beim ersten Mal Internet. Das Skript lädt dann Python 3.13 (25 MB) nach `app/cache` und
vergleicht die Prüfsumme. Die fertige App braucht weder Xcode noch ein installiertes Python.
Sie läuft nur auf der Prozessorart, auf der sie gebaut wurde (Apple oder Intel).

`app/app_bauen.command` doppelklicken. Das Skript übersetzt die App, legt sie nach
`~/Applications/ScanMyBrother.app` und startet sie. Danach kann das Terminalfenster zu,
die App läuft ohne Terminal. Nach jeder Änderung am Quelltext
erneut ausführen, denn die App enthält eigene Kopien.

Beim ersten Start fragt macOS nach dem Zugriff auf das lokale Netzwerk: erlauben.
Später änderbar unter Systemeinstellungen → Datenschutz & Sicherheit → Lokales Netzwerk.
Nach einem Neubau kann macOS noch einmal fragen.

## Dateien

| Ort | Datei | Zweck |
|---|---|---|
| `~/Applications` | `ScanMyBrother.app` | Die App (nach dem Bauen) |
| `~/Library/Application Support/ScanMyBrother` | `einstellungen.json` | Adresse des Scanners |
| | `brother_scan_server.log` | Gesendete Befehle, Antworten und Fehler (App-Menü: „Datenordner mit Log öffnen“) |
| | `nullpunkt_ok` | Entsteht nach der Bestätigung des Teststreifens. Löschen sperrt große Flächen wieder. |
| | `teststreifen.raw`, `letzter_fehler.raw` | Rohdaten für die Fehlersuche |
| Projektordner | `brother_scan_server.py` | Scan-Protokoll, PNG/PDF, Oberfläche |
| | `scan_text.py` | Unsichtbarer Text im PDF, Namensvorschläge |
| | `app/` | Quellen der App: `main.m`, `texterkennung.m`, `namensvorschlag.swift`, `Info.plist`, `AppIcon.icns`, `app_bauen.command` |
| | `server_starten.command` | Ohne App: Server im Terminal starten, dann http://localhost:8765 öffnen. Einstellungen, Log und Rohdaten liegen dann im Projektordner. Braucht Python ab 3.9, ohne Texterkennung. |
| | `README.md`, `LICENSE` | Beschreibung auf Englisch, Lizenz (GPL Version 3) |

Einstellungen, Logs, Rohdaten, `app/cache/` und `backup/` stehen in `.gitignore` und gehören nicht in
eine Veröffentlichung: Sie können private Adressen und Scan-Inhalte enthalten.

## Nutzung

1. App starten und beim ersten Mal die IP-Adresse des Scanners eintragen.
2. Farbmodus, Auflösung und Fläche wählen, dann „Scannen“ oder „Scannen und zum PDF hinzufügen“.
3. „Abbrechen“ in der Kopfzeile beendet einen laufenden Scan ordentlich.
4. „Bild sichern“ oder „PDF sichern“. Vor dem Beenden fragt die App nach, wenn gesammelte
   Seiten noch nicht als PDF gesichert sind.

## Blatteinzug

Liegt beim Start Papier im Einzug, scannt das Gerät von dort, sonst vom Vorlagenglas.

- **Ein Blatt** verhält sich wie eines vom Glas: „Scannen“ zeigt es an, „Scannen und zum
  PDF hinzufügen“ sammelt es.
- **Mehrere Blätter** werden nacheinander gescannt und kommen immer alle ins PDF. Ob ein
  zweites Blatt da ist, meldet das Gerät erst am Ende des ersten.
- „Ganze Fläche“ fordert 14 Zoll Länge an, das Gerät soll am Blattende von selbst aufhören.
- Bei Papierstau oder Abbruch bleiben die fertigen Seiten im PDF.
- „Um 180° drehen“ wird für Glas und Einzug getrennt eingestellt und gemerkt.
- Solange der Nullpunkt nicht bestätigt ist, bleibt der Einzug gesperrt.

## PDF bearbeiten

Die gesammelten Seiten lassen sich vor dem Sichern bearbeiten:

- **Große Ansicht:** Seite anklicken. Blättern mit den Knöpfen oder den Pfeiltasten, Schließen mit Esc.
- **Drehen:** mit ↻ auf der Kachel oder links/rechts in der großen Ansicht. Die Drehung steht
  nur als Angabe im PDF, das Bild selbst bleibt unverändert.
- **Reihenfolge:** Seite an die neue Stelle ziehen. Ohne Maus: Seite mit Tab auswählen und mit
  Wahltaste + Pfeil links/rechts verschieben.
- **Entfernen:** in der großen Ansicht.

Nach jeder Änderung gilt das PDF wieder als ungesichert, die App fragt dann vor dem Beenden.

## Texterkennung und Dateiname

Alles geschieht auf dem Mac, kein Dokument verlässt ihn.

- Jede gesammelte Seite wird im Hintergrund gelesen (Apples Vision, Deutsch und Englisch),
  nach dem Drehen noch einmal. Ein laufender Scan hat Vorrang.
- Der Text liegt unsichtbar über dem Bild im PDF. So lässt es sich durchsuchen, auch mit
  Spotlight, und Text kopieren.
- „PDF sichern“ wartet auf den Text und schlägt im Sichern-Dialog einen Namen vor, zum
  Beispiel „Rechnung Autoreparatur 13.6.2026“. Er ist dort frei änderbar.
- Den Namen bildet Apples lokales Sprachmodell. Nötig sind macOS 26, eingeschaltete Apple
  Intelligence und ein Xcode, das es kennt. Sein Titel muss zum Text passen, und sein Datum
  zählt nur, wenn es im Dokument steht.
- Sonst gelten feste Regeln: Dokumentart, dazu Betreff oder Firma, und das wahrscheinlichste Datum.
- Im Log steht, welcher Weg genommen wurde („Namensvorschlag: Sprachmodell“ oder „feste
  Regeln“), aber nie der Text des Dokuments.
- Gut lesbar wird Text ab etwa 200 dpi.

## Scanner wechseln

Die Adresse lässt sich unten unter „Scanner“ ändern. Danach wird der Nullpunkt neu geprüft.

Die Sprache der Seite (Deutsch/Englisch) wird oben rechts umgeschaltet und
gemerkt. Log und Startmeldungen bleiben deutsch.

| Farbmodus | Befehl | Daten |
|---|---|---|
| Farbe | `M=CGRAY` | 8 Bit je Farbkanal |
| Graustufen | `M=GRAY64` | 8 Bit je Bildpunkt, höchstens 300 dpi |
| Schwarz-Weiß | `M=TEXT` | 1 Bit je Bildpunkt, 1 = schwarz |

## Nullpunkt prüfen

Bis zur Bestätigung lässt der Server nur die ersten 5 cm der Scanfläche zu.

1. „Gerät abfragen“: bewegt nichts, zeigt die gemeldete Scanfläche.
2. „Teststreifen scannen“: Der Streifen muss an einer Blattkante beginnen.
3. Nur dann bestätigen. Die ganze Fläche ist danach freigegeben.

## Protokoll (TCP-Port 54921)

Alles läuft in einer Verbindung:

1. Das Gerät begrüßt mit `+OK 200` (oder `-NG 401`, wenn es belegt ist).
2. Abfrage: `ESC I LF R=100,100 LF M=<Farbmodus> LF 0x80`. Antwort: Länge (2 Byte), dann
   `dpiX,dpiY,Quelle,Breite mm,Breite px,Höhe mm,Höhe px`. Quelle 1 = Einzug, 2 = Glas.
3. Scan: `ESC X LF`, dann je Zeile `R= M= C=NONE B=50 N=50 U=OFF P=OFF A=x1,y1,x2,y2`,
   am Ende `0x80`. Der Zeilenumbruch direkt nach `X` ist Pflicht.
4. Bilddaten: Kopfbyte, Länge (2 Byte, niederwertiges zuerst), Daten. Eine Farbzeile sind
   drei Datensätze: `0x44` Rot, `0x48` Grün, `0x4C` Blau. Graustufen und Schwarz-Weiß
   kommen als ein Datensatz je Zeile: `0x40`.
5. Statusbytes: `0x80` Ende, `0x81` Blatt fertig und ein weiteres liegt im Einzug (dann mit
   `ESC X LF 0x80` in derselben Verbindung anfordern), `0x83` abgebrochen, `0xC2` kein Dokument,
   `0xC3` Papierstau, `0xC4` Abdeckung offen.
6. Abbruch: `ESC R` senden und die restlichen Daten auslesen.

Gemeldete Fläche bei 100 dpi: 816 × 1145 Bildpunkte (209 × 291 mm). Der Server
fragt sie vor jedem Scan für die gewählte Auflösung neu ab.

## Quellen und Rechte

Die Quellen stehen auch in der App unter „Über ScanMyBrother“.

| Quelle | Wofür genutzt | Lizenz |
|---|---|---|
| [brscan3 0.2.11](https://github.com/illwieckz/debian_copyist_brother/tree/master/material/sources/brscan3-src-0.2.11-5/brscan), Brothers Linux-Treiber (nennt den DCP-7045N) | Ablauf, Befehle, Statusbytes, Zeilenköpfe | Quellcode: GPL ab Version 2 laut Dateikopf. Dem Paket liegt auch Brothers eigene Lizenz bei (`copying.brother`). |
| [brother-mfc](http://brother-mfc.sourceforge.net/network.html), Ruud, Franklin, Dmitri | Mitschnitt des Netzwerkprotokolls | Keine angegeben |
| [mfc7400c](https://github.com/davidar/mfc7400c), David A. Roberts | Befehle, Zeilenköpfe | Eigener Code: keine angegeben. Enthaltener Brother-Code: GPL/LGPL laut `readme`. |
| [brother2](https://github.com/jmesmon/brother2), Cody P. Schafer | Gegenprobe des Ablaufs | Keine für das Projekt angegeben, eine Datei unter GPL |
| [mfc-7820n](https://github.com/corsmith/mfc-7820n), Corey Smith, Andrea Maugeri | Gegenprobe des Ablaufs | Keine angegeben |
| [brscan-mac](https://github.com/yowmamasita/brscan-mac), Ben Sarmiento | Gegenprobe des Ablaufs, Bedeutung der Schwarz-Weiß-Bits | MIT |

Die App enthält [Python](https://www.python.org) (Python Software Foundation License) in der
Fassung von [python-build-standalone](https://github.com/astral-sh/python-build-standalone).
Wer die gebaute App weitergibt, muss auch die Lizenzen von Python und der darin enthaltenen
Bibliotheken beachten. Sie sind in der Dokumentation jenes Projekts aufgeführt.

Aus keiner der Quellen in der Tabelle wurde Programmcode übernommen, und keine wird mit der App verteilt.
Der Quellcode wurde aber gelesen, eine strikte „Clean-Room“-Entwicklung war das nicht.
Genutzt wurden Angaben zum Protokoll: Befehle, Reihenfolge, Datenformat und Grenzwerte.
Solche Schnittstellen und Datenformate sind nach EU-Recht grundsätzlich nicht
urheberrechtlich geschützt (Software-Richtlinie 2009/24/EG Art. 1 Abs. 2; EuGH C-406/10,
SAS Institute). Das ist eine Einschätzung und keine Rechtsberatung.

ScanMyBrother steht unter der GNU General Public License, Version 3 oder neuer (siehe
`LICENSE`), ohne jede Gewährleistung. Die Musik in den beiden Videos, „MiniHouse“ von
helixrider (Michael Massoth), fällt nicht darunter, alle Rechte vorbehalten. „Brother“ ist eine Marke von Brother Industries, Ltd.;
das Projekt ist inoffiziell und nicht mit Brother verbunden.
