#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Michael Massoth <https://helixrider.de>
#
# ScanMyBrother ist freie Software: Weitergabe und Veraenderung unter der GNU
# General Public License, Version 3 oder neuer. Ohne jede Gewaehrleistung.
# Der Lizenztext liegt in der Datei LICENSE.
"""
ScanMyBrother -- lokaler Webserver zum Scannen mit dem Brother DCP-7045N
ueber dessen Netzwerk-Scan-Protokoll (TCP-Port 54921).

Nur Python-Standardbibliothek, laeuft ab Python 3.9.

Normalerweise startet ihn die Mac-App ScanMyBrother selbst. Ohne App:
    python3 brother_scan_server.py    und dann  http://localhost:8765
Die Seite ist nur von diesem Rechner aus erreichbar.

Ablauf eines Scans (alles in EINER Verbindung):
    1. verbinden und auf die Begruessung "+OK 200" warten
    2. ESC I  -> Geraet nennt Aufloesung, Scanquelle und maximale Flaeche
    3. ESC X  -> Scan starten
    4. Datensaetze lesen, bis das Geraet das Endezeichen 0x80 schickt.
       Liegt im Einzug ein weiteres Blatt, kommt stattdessen 0x81. Dann
       fordert "ESC X" ohne Parameter das naechste Blatt an.
    Bei Abbruch oder Fehler waehrend des Scans: ESC R senden und die
    restlichen Daten auslesen, erst dann trennen.

Texterkennung und Dateinamen stehen in scan_text.py.
Quellen des Protokollwissens: siehe README.md
"""

import contextlib
import errno
import hashlib
import http.server
import itertools
import json
import os
import re
import signal
import socket
import socketserver
import struct
import sys
import threading
import time
import urllib.parse
import zlib

import scan_text

SCANNER_IP = ""          # kommt aus einstellungen.json, siehe load_settings()
SCANNER_PORT = 54921
SERVER_PORT = int(os.environ.get("SCANMYBROTHER_PORT", "8765"))
IN_APP = "SCANMYBROTHER_APP" in os.environ       # von der Mac-App gestartet

CONNECT_TIMEOUT = 5.0    # Verbindungsaufbau
REPLY_TIMEOUT = 5.0      # Begruessung und Antwort auf ESC I
IDLE_TIMEOUT = 120.0     # laengste erlaubte Datenpause waehrend eines Scans
CONNECT_ATTEMPTS = 4     # nur VOR dem Startbefehl, da bewegt sich noch nichts
CONNECT_PAUSE = 1.0
POLL = 0.25              # so oft wird waehrend des Lesens auf Abbruch geprueft

STRIP_INCH = 2.0         # Teststreifen: 2 Zoll = rund 5 cm
SOURCE_FEEDER, SOURCE_GLASS = 1, 2     # Scanquelle in der ESC-I-Antwort
FEEDER_INCH = 14.0       # laengstes Blatt im Einzug, das Geraet endet am Blattende
A4_INCH = 297 / 25.4     # nur fuer die Fortschrittsanzeige beim Einzug

DATA_DIR = os.environ.get("SCANMYBROTHER_DATA",
                          os.path.dirname(os.path.abspath(__file__)))
SETTINGS_FILE = os.path.join(DATA_DIR, "einstellungen.json")
ZERO_OK_FILE = os.path.join(DATA_DIR, "nullpunkt_ok")
LOG_FILE = os.path.join(DATA_DIR, "brother_scan_server.log")
STRIP_RAW_FILE = os.path.join(DATA_DIR, "teststreifen.raw")
ERROR_RAW_FILE = os.path.join(DATA_DIR, "letzter_fehler.raw")

with open(os.path.abspath(__file__), "rb") as _f:
    BUILD = hashlib.sha256(_f.read()).hexdigest()


def log(*parts):
    """Schreibt in die Logdatei und ins Terminal. Darf nie scheitern: Beim
    Schliessen des Terminalfensters muss ein Scan noch sauber enden koennen."""
    line = " ".join([time.strftime("%Y-%m-%d %H:%M:%S"), *map(str, parts)])
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    try:
        print(line, flush=True)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------- Protokoll

MESSAGES = {
    "bad_reply": ("Unverständliche Antwort des Scanners: {0}",
                  "Unexpected reply from the scanner: {0}"),
    "busy": ("Der Scanner ist gerade belegt. Bitte kurz warten und erneut versuchen.",
             "The scanner is busy. Please wait a moment and try again."),
    "unreachable": ("Scanner nicht erreichbar ({0}). Bitte kurz warten und erneut versuchen.",
                    "Cannot reach the scanner ({0}). Please wait a moment and try again."),
    "no_route": ("Der Scanner ist unter {0} nicht erreichbar. Ist er eingeschaltet? Sonst in den "
                 "Systemeinstellungen unter Datenschutz & Sicherheit > Lokales Netzwerk "
                 "ScanMyBrother erlauben.",
                 "Cannot reach the scanner at {0}. Is it switched on? Otherwise allow "
                 "ScanMyBrother in System Settings under Privacy & Security > Local Network."),
    "closed": ("Der Scanner hat die Verbindung geschlossen.",
               "The scanner closed the connection."),
    "lost": ("Verbindung zum Scanner abgebrochen ({0}).",
             "Lost the connection to the scanner ({0})."),
    "silent": ("Der Scanner antwortet seit {0:.0f} s nicht mehr.",
               "The scanner has not responded for {0:.0f} s."),
    "cancelled": ("Scan abgebrochen.", "Scan cancelled."),
    "cancelled_device": ("Der Scanner hat den Scan abgebrochen.",
                         "The scanner cancelled the scan."),
    "no_document": ("Der Scanner meldet: kein Dokument.",
                    "The scanner reports: no document."),
    "jam": ("Der Scanner meldet einen Papierstau im Einzug.",
            "The scanner reports a paper jam in the feeder."),
    "cover": ("Der Scanner meldet: Abdeckung offen.",
              "The scanner reports: cover open."),
    "device_error": ("Der Scanner meldet Fehler 0x{0:02x}.",
                     "The scanner reports error 0x{0:02x}."),
    "bad_data": ("Die Bilddaten passen nicht zusammen (Zeile {0}). Rohdaten: {1}",
                 "The image data is inconsistent (line {0}). Raw data: {1}"),
    "no_lines": ("Der Scanner hat keine Bildzeilen geliefert.",
                 "The scanner sent no image lines."),
    "feeder": ("Im Einzug liegt Papier. Bitte herausnehmen, der Teststreifen muss vom "
               "Vorlagenglas kommen.",
               "There is paper in the feeder. Please remove it, the test strip has to be "
               "scanned from the glass."),
    "empty_area": ("Der gewählte Bereich ist leer oder liegt außerhalb der Scanfläche.",
                   "The selected area is empty or outside the scan area."),
    "zero_first": ("Bitte zuerst den Teststreifen scannen und bestätigen, dass er an der "
                   "Blattkante beginnt.",
                   "Please scan the test strip first and confirm that it starts at the "
                   "edge of the sheet."),
    "bad_input": ("Ungültige Einstellung: {0}", "Invalid setting: {0}"),
    "no_address": ("Bitte zuerst die Adresse des Scanners eintragen.",
                   "Please enter the scanner address first."),
    "bad_address": ("Das ist keine gültige Adresse. Beispiel: 192.168.0.50",
                    "That is not a valid address. Example: 192.168.0.50"),
    "running": ("Es läuft bereits ein Vorgang am Scanner.",
                "The scanner is already in use."),
    "no_pages": ("Keine Seiten gesammelt.", "No pages collected."),
    "page_gone": ("Die gesammelten Seiten haben sich inzwischen geändert. Bitte noch einmal "
                  "versuchen.",
                  "The collected pages have changed in the meantime. Please try again."),
    "unexpected": ("Unerwarteter Fehler: {0}", "Unexpected error: {0}"),
}


class ScanError(Exception):
    """Fehler mit einer Meldung fuer die Seite, auf Deutsch und Englisch."""

    def __init__(self, key, *values):
        self.key = key
        self.texts = {lang: text.format(*values)
                      for lang, text in zip(("de", "en"), MESSAGES[key])}
        super().__init__(self.texts["de"])


STATUS_END = 0x80
STATUS_PAGE_END = 0x81
STATUS_CANCELLED = (0x83, 0xE3)
STATUS_ERRORS = {
    0xC2: "no_document",
    0xC3: "jam",
    0xC4: "cover",
}


def command(letter, params):
    """ESC <Buchstabe> LF, dann je Parameter eine Zeile, am Ende 0x80.
    Der Zeilenumbruch direkt nach dem Buchstaben ist Pflicht."""
    lines = [letter] + [f"{key}={value}" for key, value in params]
    return b"\x1b" + "\n".join(lines).encode("ascii") + b"\n\x80"


MODES = {
    "color": "CGRAY",            # 24-Bit-Farbe, trotz des Namens
    "gray": "GRAY64",            # 8 Bit je Bildpunkt
    "bw": "TEXT",                # 1 Bit je Bildpunkt
}
GRAY_MAX_DPI = 300               # wie in Brothers Treiber


def query_command(dpi, mode):
    return command("I", [("R", f"{dpi},{dpi}"), ("M", MODES[mode])])


def scan_command(dpi_x, dpi_y, mode, area):
    return command("X", [
        ("R", f"{dpi_x},{dpi_y}"),
        ("M", MODES[mode]),
        ("C", "NONE"),
        ("B", 50),
        ("N", 50),
        ("U", "OFF"),
        ("P", "OFF"),
        ("A", ",".join(str(v) for v in area)),
    ])


class Limits:
    """Antwort des Geraets auf ESC I."""

    def __init__(self, text):
        try:
            values = [int(v) for v in text.strip(" ,\r\n\x00").split(",")]
            (self.dpi_x, self.dpi_y, self.source, self.width_mm,
             self.max_x, self.height_mm, self.max_y) = values[:7]
        except ValueError:
            raise ScanError("bad_reply", repr(text))
        if (min(self.dpi_x, self.dpi_y, self.max_x) <= 0
                or (self.source == SOURCE_GLASS and self.max_y <= 0)):
            raise ScanError("bad_reply", repr(text))

    def as_dict(self):
        return dict(vars(self))


class Connection:
    """Eine Sitzung mit dem Scanner."""

    def __init__(self):
        self.sock = None
        self.buf = bytearray()
        self.scanning = False

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.scanning:
                self._stop_scan()
        finally:
            self.close()

    def open(self):
        """Verbindet und wartet auf die Begruessung. Wiederholen ist hier
        ungefaehrlich: Es wurde noch kein Startbefehl gesendet."""
        problem = None
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            if attempt > 1:
                time.sleep(CONNECT_PAUSE)
            try:
                self.buf.clear()
                self.sock = socket.create_connection(
                    (SCANNER_IP, SCANNER_PORT), timeout=CONNECT_TIMEOUT)
                greeting = self._read_line(REPLY_TIMEOUT)
                if greeting.startswith(b"+OK"):
                    return
                if greeting.startswith(b"-NG"):
                    problem = ScanError("busy")
                else:
                    problem = ScanError("bad_reply", repr(greeting))
            except OSError as e:
                if e.errno == errno.EHOSTUNREACH:   # auch bei gesperrtem lokalen Netzwerk
                    problem = ScanError("no_route", SCANNER_IP)
                else:
                    problem = ScanError("unreachable", e)
            except ScanError as e:
                problem = e
            log(f"Verbindungsversuch {attempt}: {problem}")
            self.close()
        raise problem

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    # -- Lesen

    def _receive(self, wait):
        """Holt Daten in den Puffer. False, wenn in `wait` Sekunden nichts kam."""
        self.sock.settimeout(wait)
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return False
        if not data:
            raise ScanError("closed")
        self.buf += data
        return True

    def _fill(self, count, timeout, cancel=None):
        """Wartet, bis `count` Bytes im Puffer sind. `timeout` begrenzt die
        Pause OHNE neue Daten, nicht die Gesamtdauer."""
        last = time.monotonic()
        while len(self.buf) < count:
            if cancel is not None and cancel.is_set():
                raise ScanError("cancelled")
            if self._receive(POLL):
                last = time.monotonic()
            elif time.monotonic() - last > timeout:
                raise ScanError("silent", timeout)

    def _take(self, count):
        data = bytes(self.buf[:count])
        del self.buf[:count]
        return data

    def _read_line(self, timeout):
        while b"\n" not in self.buf:
            if len(self.buf) > 200:
                raise ScanError("bad_reply", repr(bytes(self.buf[:40])))
            self._fill(len(self.buf) + 1, timeout)
        return self._take(self.buf.index(b"\n") + 1)

    # -- Befehle

    def query(self, dpi, mode):
        cmd = query_command(dpi, mode)
        log("sende", cmd)
        self.sock.sendall(cmd)
        self._fill(2, REPLY_TIMEOUT)
        length = struct.unpack("<H", self._take(2))[0]
        if not 13 <= length <= 200:
            raise ScanError("bad_reply", length)
        self._fill(length, REPLY_TIMEOUT)
        text = self._take(length).decode("ascii", errors="replace")
        # Ein moeglicher Nachlaeufer darf nicht als Scan-Ende gelesen werden.
        if self._receive(0.3) or self.buf:
            log("Nachlaeufer nach der Abfrage verworfen:", bytes(self.buf))
            self.buf.clear()
        log("Geraet meldet", text)
        return Limits(text)

    def start(self, limits, mode, area, cancel):
        """Startet den Scan. Die Daten holt danach read_sheet()."""
        if cancel.is_set():
            raise ScanError("cancelled")
        cmd = scan_command(limits.dpi_x, limits.dpi_y, mode, area)
        log("sende", cmd)
        self.scanning = True
        self.sock.sendall(cmd)

    def next_sheet(self, cancel):
        """Fordert das naechste Blatt aus dem Einzug an."""
        if cancel.is_set():
            raise ScanError("cancelled")
        cmd = command("X", [])
        log("sende", cmd)
        self.sock.sendall(cmd)

    def read_sheet(self, cancel, on_record):
        """Liest ein Blatt. Liefert die Datensaetze als Liste
        [(Kopfbyte, Nutzdaten), ...] und ob ein weiteres Blatt bereitliegt."""
        records = []
        while True:
            self._fill(1, IDLE_TIMEOUT, cancel)
            head = self.buf[0]
            if head == 0:                       # leere (weisse) Zeile ohne Daten
                self._take(1)
                records.append((0, b""))
                continue
            if head & 0x80:                     # Statusmeldung statt Bilddaten
                self._take(1)
                self.scanning = head == STATUS_PAGE_END
                log(f"Status 0x{head:02x} nach {len(records)} Datensaetzen")
                if head in (STATUS_END, STATUS_PAGE_END):
                    return records, head == STATUS_PAGE_END
                if head in STATUS_CANCELLED:
                    raise ScanError("cancelled_device")
                if head in STATUS_ERRORS:
                    raise ScanError(STATUS_ERRORS[head])
                raise ScanError("device_error", head)
            self._fill(3, IDLE_TIMEOUT, cancel)
            length = self.buf[1] | self.buf[2] << 8
            self._fill(3 + length, IDLE_TIMEOUT, cancel)
            records.append((head, self._take(3 + length)[3:]))
            on_record(len(records))

    def _stop_scan(self):
        """Laufenden Scan ordentlich beenden: ESC R senden und lesen, bis
        eine Sekunde lang nichts mehr kommt."""
        self.scanning = False
        log("sende Abbruch ESC R")
        try:
            self.sock.sendall(b"\x1bR")
            end = time.monotonic() + 20
            quiet_since = time.monotonic()
            while time.monotonic() < end and time.monotonic() - quiet_since < 1.0:
                self.buf.clear()
                if self._receive(POLL):
                    quiet_since = time.monotonic()
        except (OSError, ScanError) as e:
            log("Verbindung beim Abbruch beendet:", e)


# ---------------------------------------------------------------- Bilddaten

def unpack_bits(data):
    """PackBits-Lauflaengenkodierung entpacken."""
    out = bytearray()
    i = 0
    while i < len(data):
        n = data[i]
        i += 1
        if n < 128:
            out += data[i:i + n + 1]
            i += n + 1
        elif n > 128:
            out += data[i:i + 1] * (257 - n)
            i += 1
    return bytes(out)


MONO, RED, GREEN, BLUE = 0x00, 0x04, 0x08, 0x0C
FLIP_BITS = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))
INVERT = bytes(255 - i for i in range(256))
WHITE_SHARE = bytes(bin(i).count("1") * 255 // 8 for i in range(256))


def decode_records(records, mode, rotate180):
    """Setzt aus den Datensaetzen (Breite, Bildzeilen) zusammen.

    Farbe: je Zeile drei Datensaetze (Rot, Gruen, Blau) mit eigenem Kopf.
    Graustufen: ein Datensatz je Zeile, 1 Byte je Bildpunkt, 0 = schwarz.
    Schwarz-Weiss: ein Datensatz je Zeile, 1 Bit je Bildpunkt, 1 = schwarz;
    hier umgekehrt, weil in PNG und PDF 0 schwarz ist."""
    step = -1 if rotate180 else 1
    channels = (RED, GREEN, BLUE) if mode == "color" else (MONO,)
    rows = []
    planes = {}
    size = None
    blank = 0                    # leere Zeilen, bevor die Breite bekannt ist
    for head, data in records:
        if head == 0:
            if size is None:
                blank += 1
            else:
                rows.append(b"\xff" * (size * len(channels)))
            continue
        channel = head & 0x1C
        if head & 0x03 == 2:
            data = unpack_bits(data)
        if size is None:
            size = len(data)
        if channel not in channels or channel in planes or len(data) != size or not size:
            raise ScanError("bad_data", len(rows) + 1, ERROR_RAW_FILE)
        planes[channel] = data[::step]
        if len(planes) < len(channels):
            continue
        if mode == "color":
            row = bytearray(size * 3)
            for i, c in enumerate(channels):
                row[i::3] = planes[c]
            rows.append(bytes(row))
        elif mode == "bw":
            row = planes[MONO].translate(INVERT)
            rows.append(row.translate(FLIP_BITS) if rotate180 else row)
        else:
            rows.append(planes[MONO])
        planes = {}
    if not rows:
        raise ScanError("no_lines")
    if planes:                   # Blatt endete mitten in einer Farbzeile
        log("unvollstaendige letzte Zeile verworfen")
    rows[:0] = [b"\xff" * (size * len(channels))] * blank
    if rotate180:
        rows.reverse()
    return size * 8 if mode == "bw" else size, rows


# Modus -> Bit je Farbkanal, PNG-Farbtyp, PDF-Farbraum
FORMATS = {"color": (8, 2, "/DeviceRGB"), "gray": (8, 0, "/DeviceGray"),
           "bw": (1, 0, "/DeviceGray")}


def build_png(page, level=6):
    raw = b"".join(b"\x00" + row for row in page["rows"])
    bits, color_type, _ = FORMATS[page["mode"]]

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", page["width"], page["height"], bits, color_type, 0, 0, 0)
    phys = struct.pack(">IIB", round(page["dpi_x"] / 0.0254),
                       round(page["dpi_y"] / 0.0254), 1)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"pHYs", phys)
            + chunk(b"IDAT", zlib.compress(raw, level)) + chunk(b"IEND", b""))


def shrink(page, step):
    """Nur jeden `step`-ten Bildpunkt behalten (Farbe und Graustufen)."""
    rows = []
    for row in page["rows"][::step]:
        if page["mode"] == "color":
            planes = [row[i::3][::step] for i in range(3)]
            row = bytearray(len(planes[0]) * 3)
            for i in range(3):
                row[i::3] = planes[i]
        else:
            row = row[::step]
        rows.append(bytes(row))
    width = len(rows[0]) // (3 if page["mode"] == "color" else 1)
    return {"mode": page["mode"], "rows": rows, "width": width, "height": len(rows),
            "dpi_x": page["dpi_x"] / step, "dpi_y": page["dpi_y"] / step}


def build_thumbnail(page):
    """Verkleinerte Fassung fuer die Uebersicht, rund 50 dpi."""
    if page["mode"] != "bw":
        return build_png(shrink(page, max(1, page["dpi_x"] // 50)))
    # Schwarz-Weiss: je Byte ein Grauwert aus dem Anteil weisser Punkte
    rows = [row.translate(WHITE_SHARE) for row in page["rows"][::8]]
    return build_png({"mode": "gray", "rows": rows, "width": len(rows[0]), "height": len(rows),
                      "dpi_x": page["dpi_x"] / 8, "dpi_y": page["dpi_y"] / 8})


def pdf_page(page):
    """Seite so ablegen, wie sie im PDF gebraucht wird (komprimiert).
    `turn` ist die spaeter gewaehlte Drehung im Uhrzeigersinn in Grad."""
    return {"width": page["width"], "height": page["height"], "mode": page["mode"],
            "dpi_x": page["dpi_x"], "dpi_y": page["dpi_y"], "turn": 0,
            "lines": [], "lines_turn": None,     # erkannter Text und seine Drehung
            "points": (page["width"] / page["dpi_x"] * 72,
                       page["height"] / page["dpi_y"] * 72),
            "data": zlib.compress(b"".join(page["rows"]), 6)}


def page_image(entry):
    """PNG einer gesammelten Seite fuer die grosse Ansicht. Ueber 300 dpi
    reicht jeder zweite Bildpunkt; Schwarz-Weiss ist auch voll noch klein."""
    data = zlib.decompress(entry["data"])
    size = len(data) // entry["height"]
    rows = [data[i:i + size] for i in range(0, len(data), size)]
    page = {**entry, "rows": rows}
    if entry["mode"] != "bw" and entry["dpi_x"] > 300:
        page = shrink(page, 2)
    return build_png(page, level=1)


def build_pdf(pages):
    """Minimales Mehrseiten-PDF: je Seite ein seitenfuellendes Bild, darueber
    unsichtbar der erkannte Text, damit man darin suchen und kopieren kann."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    kids = []

    def add(body):
        objects.append(body)
        return len(objects)

    def stream(entries, data):
        return (f"<< {entries} /Length {len(data)} >>\nstream\n".encode("ascii")
                + data + b"\nendstream")

    font = add(scan_text.PDF_FONT.encode("ascii"))
    for page in pages:
        w, h = page["points"]
        bits, _, space = FORMATS[page["mode"]]
        image = add(stream(
            f"/Type /XObject /Subtype /Image /Width {page['width']} "
            f"/Height {page['height']} /ColorSpace {space} "
            f"/BitsPerComponent {bits} /Filter /FlateDecode", page["data"]))
        commands = f"q {w:.2f} 0 0 {h:.2f} 0 0 cm /Im0 Do Q".encode("ascii")
        if page["lines"] and page["lines_turn"] == page["turn"]:
            commands += b"\n" + scan_text.pdf_text(page["lines"], page["turn"], w, h)
        content = add(stream("/Filter /FlateDecode", zlib.compress(commands)))
        kids.append(add(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w:.2f} {h:.2f}] "
            f"/Rotate {page['turn']} "
            f"/Resources << /XObject << /Im0 {image} 0 R >> "
            f"/Font << /F0 {font} 0 R >> >> "
            f"/Contents {content} 0 R >>".encode("ascii")))

    refs = " ".join(f"{n} 0 R" for n in kids)
    objects[1] = f"<< /Type /Pages /Kids [{refs}] /Count {len(kids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode("ascii")
    return bytes(out)


# ---------------------------------------------------------------- Scan-Ablauf

SCAN_LOCK = threading.Lock()     # der Scanner kann nur eine Sitzung zugleich
CANCEL = threading.Event()
PROGRESS = {"lines": 0, "total": 0, "sheet": 0}     # sheet: Blatt im Einzug, 0 = Glas
PAGES = []                       # gesammelte Seiten fuer das PDF
PAGE_IDS = itertools.count(1)
LAST_NAME = {"text": None, "name": "", "source": ""}     # letzter Namensvorschlag
PAGES_LOCK = threading.Lock()
TEXT_NEWS = threading.Condition(PAGES_LOCK)   # neue Seite, Drehung oder neuer Text
LAST_SCAN = {"png": None}        # fuer "Bild sichern"


def load_settings():
    global SCANNER_IP
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            SCANNER_IP = str(json.load(f).get("scanner", ""))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError) as e:
        log("Einstellungen nicht lesbar:", e)


def set_scanner(address):
    """Neue Scanner-Adresse speichern. Fuer ein anderes Geraet muss der
    Nullpunkt neu bestaetigt werden, deshalb verfaellt die Bestaetigung."""
    global SCANNER_IP
    address = address.strip()
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", address):
        raise ScanError("bad_address")
    if re.fullmatch(r"[0-9.]+", address):
        try:
            socket.inet_pton(socket.AF_INET, address)
        except OSError:
            raise ScanError("bad_address")
    if not SCAN_LOCK.acquire(blocking=False):
        raise ScanError("running")
    try:
        if address != SCANNER_IP:
            if zero_confirmed():
                os.remove(ZERO_OK_FILE)
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump({"scanner": address}, f)
            SCANNER_IP = address
            log("Scanner-Adresse:", address)
    finally:
        SCAN_LOCK.release()


def zero_confirmed():
    return os.path.exists(ZERO_OK_FILE)


def choose_area(limits, kind, custom):
    """Berechnet x1,y1,x2,y2 in Punkten, begrenzt auf die Flaeche, die das
    Geraet selbst fuer diese Aufloesung gemeldet hat."""
    if limits.source == SOURCE_FEEDER:
        if not zero_confirmed():
            raise ScanError("feeder")
        max_y = round(FEEDER_INCH * limits.dpi_y)
    elif limits.source == SOURCE_GLASS:
        max_y = limits.max_y
    else:
        raise ScanError("bad_reply", f"Quelle/source {limits.source}")
    strip = min(round(STRIP_INCH * limits.dpi_y), max_y)
    if kind == "strip":
        x1, y1, x2, y2 = 0, 0, limits.max_x, strip
    elif kind == "full":
        x1, y1, x2, y2 = 0, 0, limits.max_x, max_y
    else:
        x1, y1, x2, y2 = custom
    x2 = min(x2, limits.max_x)
    y2 = min(y2, max_y)
    # Links und rechts auf Vielfache von 16 runden, wie es das Geraet erwartet.
    x1 = (max(0, x1) + 8) // 16 * 16
    x2 = min((x2 + 8) // 16 * 16, limits.max_x // 16 * 16)
    y1 = max(0, y1)
    if x2 - x1 < 16 or y2 <= y1:
        raise ScanError("empty_area")
    if y2 > strip and not zero_confirmed():
        raise ScanError("zero_first")
    return x1, y1, x2, y2


@contextlib.contextmanager
def session():
    """Genau eine Sitzung zugleich; Netzwerkfehler als ScanError."""
    if not SCANNER_IP:
        raise ScanError("no_address")
    if not SCAN_LOCK.acquire(blocking=False):
        raise ScanError("running")
    try:
        CANCEL.clear()
        PROGRESS.update(lines=0, total=0, sheet=0)
        with Connection() as conn:
            yield conn
    except OSError as e:
        raise ScanError("lost", e)
    finally:
        SCAN_LOCK.release()


def save_records(path, records):
    """Rohdaten fuer die Fehlersuche ablegen."""
    with open(path, "wb") as f:
        for head, data in records:
            f.write(struct.pack("<BH", head, len(data)) + data)


def run_query(dpi, mode):
    with session() as conn:
        return conn.query(dpi, mode)


def make_page(records, mode, limits, rotate180):
    try:
        width, rows = decode_records(records, mode, rotate180)
    except ScanError:
        save_records(ERROR_RAW_FILE, records)
        raise
    log(f"Seite fertig ({mode}): {width} x {len(rows)} Pixel")
    return {"mode": mode, "width": width, "height": len(rows), "rows": rows,
            "dpi_x": limits.dpi_x, "dpi_y": limits.dpi_y}


def add_page(page):
    entry = pdf_page(page)
    entry["thumbnail"] = build_thumbnail(page)
    with PAGES_LOCK:
        entry["id"] = next(PAGE_IDS)
        PAGES.append(entry)
        TEXT_NEWS.notify_all()


def find_page(page_id):
    for page in list(PAGES):
        if str(page["id"]) == page_id:
            return page
    raise ScanError("page_gone")


def turn_page(page_id, degrees):
    if degrees not in ("90", "-90"):
        raise ScanError("bad_input", degrees)
    with PAGES_LOCK:
        page = find_page(page_id)
        page["turn"] = (page["turn"] + int(degrees)) % 360
        TEXT_NEWS.notify_all()


def remove_page(page_id):
    with PAGES_LOCK:
        PAGES.remove(find_page(page_id))


def order_pages(ids):
    """Neue Reihenfolge. Sie muss genau die vorhandenen Seiten nennen, sonst
    hat sich inzwischen etwas geaendert und nichts wird umsortiert."""
    with PAGES_LOCK:
        by_id = {str(page["id"]): page for page in PAGES}
        if sorted(ids) != sorted(by_id):
            raise ScanError("page_gone")
        PAGES[:] = [by_id[i] for i in ids]


def unread_pages():
    """Seiten, deren Text noch fehlt oder von einer frueheren Drehung stammt."""
    if not scan_text.can_read():
        return []
    return [page for page in PAGES if page["lines_turn"] != page["turn"]]


def read_pages():
    """Laeuft im Hintergrund und erkennt den Text jeder neuen Seite."""
    while True:
        with TEXT_NEWS:
            while not unread_pages():
                TEXT_NEWS.wait()
        # Der Scanner hat Vorrang: Werden seine Daten nicht zuegig abgeholt,
        # haelt er den Schlitten mitten auf der Seite an.
        while SCAN_LOCK.locked():
            time.sleep(0.2)
        with TEXT_NEWS:
            if not unread_pages():
                continue
            page = unread_pages()[0]
            turn = page["turn"]
        started = time.monotonic()
        lines = []
        try:
            lines = scan_text.read_page(page_image(page), turn, log)
        except Exception as e:               # der Thread darf nie enden
            log("Texterkennung fehlgeschlagen:", type(e).__name__, e)
        log(f"Text erkannt: {len(lines)} Zeilen, {time.monotonic() - started:.1f} s")
        with TEXT_NEWS:
            page["lines"], page["lines_turn"] = lines, turn
            TEXT_NEWS.notify_all()


def prepare_pdf():
    """Wartet auf den Text aller Seiten und schlaegt einen Dateinamen vor."""
    with TEXT_NEWS:
        TEXT_NEWS.wait_for(lambda: not unread_pages(), timeout=180)
        text = "\n".join(scan_text.plain_text(page["lines"]) for page in PAGES)
    if LAST_NAME["text"] != text:
        name, source = scan_text.suggest_name(text, log)
        LAST_NAME.update(text=text, name=name, source=source)
        log("Namensvorschlag:", {"model": "Sprachmodell", "rules": "feste Regeln"}.get(source, "keiner"))
    return {"name": LAST_NAME["name"] or time.strftime("scan-%Y%m%d-%H%M%S"),
            "source": LAST_NAME["source"]}


def run_scan(mode, dpi, kind, custom, rotate_glass, rotate_feeder, add):
    """Scannt vom Glas oder, wenn dort Papier liegt, aus dem Einzug.

    Ein einzelnes Blatt aus dem Einzug wird behandelt wie eines vom Glas. Bei
    mehreren kommen alle Seiten ins PDF, unabhaengig von `add`. Ob ein zweites
    Blatt da ist, meldet das Geraet erst am Ende des ersten."""
    per_line = 3 if mode == "color" else 1
    LAST_SCAN["png"] = None
    first, sheets = None, 0
    with session() as conn:
        limits = conn.query(dpi, mode)
        area = choose_area(limits, kind, custom)
        feeder = limits.source == SOURCE_FEEDER
        lines = area[3] - area[1]
        if feeder and kind == "full":
            lines = round(A4_INCH * limits.dpi_y)
        PROGRESS.update(total=lines, sheet=1 if feeder else 0)
        conn.start(limits, mode, area, CANCEL)
        try:
            while True:
                records, more = conn.read_sheet(
                    CANCEL, lambda count: PROGRESS.update(lines=count // per_line))
                if not records and sheets:
                    break
                if kind == "strip":
                    save_records(STRIP_RAW_FILE, records)
                page = make_page(records, mode, limits,
                                 rotate_feeder if feeder else rotate_glass)
                sheets += 1
                if sheets == 1:
                    first = page
                else:
                    if sheets == 2:
                        add_page(first)
                    add_page(page)
                if not (more and feeder):
                    conn.scanning = False
                    break
                PROGRESS.update(lines=0, sheet=sheets + 1)
                conn.next_sheet(CANCEL)
        except (ScanError, OSError) as e:
            if not (sheets and getattr(e, "key", "") == "no_document"):
                if sheets == 1:          # das fertige erste Blatt nicht verlieren
                    add_page(first)
                raise
    if sheets == 1:
        LAST_SCAN["png"] = build_png(first)
        if add:
            add_page(first)
    log(f"Scan beendet, Blaetter: {sheets}")
    return {"sheets": sheets, "feeder": feeder}


# ---------------------------------------------------------------- Weboberflaeche

PAGE = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ScanMyBrother</title>
<style>
  :root { color-scheme: light dark; --line: #8886; --soft: #8882;
          --violet: #4a1fd6; --deep: #1c0757; --lime: #d2ff3a; }
  * { box-sizing: border-box; }
  body { font: 15px/1.5 -apple-system, sans-serif; margin: 0; }
  main { max-width: 760px; margin: 0 auto; padding: 24px 16px 40px; }
  h2 { font-size: 18px; margin: 0 0 8px; }
  p { margin: 8px 0; }
  button, select, input { font: inherit; accent-color: #7f5cff; }
  button { padding: 7px 14px; cursor: pointer; }
  button:disabled { opacity: .45; cursor: default; }
  button.main { background: var(--violet); color: #fff; border: 1px solid #7f5cff; border-radius: 6px; }

  /* Kopfzeile: bleibt beim Scrollen stehen und zeigt, was der Scanner tut */
  header { position: sticky; top: 0; z-index: 1; background: var(--violet); color: #fff; }
  .head { max-width: 760px; margin: 0 auto; padding: 14px 16px 12px; display: grid;
          grid-template-columns: 1fr auto; gap: 6px 16px; align-items: center; }
  h1 { font-size: 30px; line-height: 1.1; font-weight: 800; letter-spacing: -.02em; margin: 0; color: var(--lime); }
  header button { background: transparent; color: var(--lime); border: 2px solid var(--lime); border-radius: 0; font-weight: 600; }
  header button:focus-visible { outline: 3px solid #fff; outline-offset: 2px; }
  #lang { display: flex; }
  #lang button { padding: 3px 10px; }
  #lang button + button { border-left: 0; }
  #lang button[aria-pressed=true] { background: var(--lime); color: var(--deep); }
  .now { grid-column: 1 / -1; display: flex; gap: 12px; align-items: center; min-height: 36px; }
  #status { flex: 1; font-size: 16px; font-weight: 600; }
  #status.error { background: #fff; color: #b3001b; padding: 5px 10px; }
  #cancel { padding: 4px 14px; background: var(--lime); color: var(--deep); }
  .lamp { height: 8px; background: var(--deep); overflow: hidden; }
  .lamp i { display: block; height: 100%; background: var(--lime); transform: scaleX(0); transform-origin: left; }
  .lamp.go i { transition: transform .6s linear; }
  .lamp.wait i { transform: none; width: 18%; animation: seek 1.4s ease-in-out infinite alternate; }
  @keyframes seek { from { margin-left: 0 } to { margin-left: 82% } }
  @media (prefers-reduced-motion: reduce) { .lamp.go i { transition: none } .lamp.wait i { animation: none } }
  @media (max-width: 480px) { h1 { font-size: 24px } }

  section { border-top: 1px solid var(--line); padding: 20px 0; margin-top: 24px; }
  .row { display: flex; gap: 12px 16px; flex-wrap: wrap; align-items: end; margin: 12px 0; }
  .row label { display: grid; gap: 2px; font-size: 13px; }
  #device .row { align-items: center; }
  .row label.check { display: flex; gap: 6px; }
  fieldset { border: 0; padding: 0; margin: 0; display: flex; gap: 0 14px; flex-wrap: wrap; font-size: 13px; }
  legend { padding: 0; }
  .hint { font-size: 13px; opacity: .75; }
  .row input[type=number] { width: 80px; }
  .notice { background: var(--soft); border-radius: 8px; padding: 14px 16px; margin-bottom: 20px; }
  #preview { max-width: 100%; border: 1px solid var(--line); margin-top: 8px; }
  /* Uebersicht: quadratische Felder, damit gedrehte Seiten immer hineinpassen */
  #thumbs { list-style: none; display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 12px; margin: 12px 0; padding: 0; }
  #thumbs li { background: var(--soft); border-radius: 8px; padding: 8px; cursor: grab; user-select: none; -webkit-user-select: none; -webkit-user-drag: element; }
  #thumbs li.dragged { opacity: .35; outline: 3px solid var(--violet); }
  .open { aspect-ratio: 1; display: grid; place-items: center; cursor: pointer; border-radius: 4px; }
  .open:focus-visible { outline: 3px solid #7f5cff; }
  .open img { max-width: 100%; max-height: 100%; min-width: 0; min-height: 0; box-shadow: 0 1px 5px #0006; pointer-events: none; }
  .open, .stage { overflow: hidden; }
  #thumbs .tools { display: flex; justify-content: space-between; align-items: center; margin-top: 6px; font-size: 13px; }
  #thumbs .tools button { padding: 1px 9px; }

  #viewer { width: 100vw; height: 100vh; max-width: none; max-height: none; border: 0; padding: 0; background: var(--deep); color: #fff; }
  #viewer[open] { display: grid; grid-template-rows: auto 1fr; }
  #viewer .bar { display: flex; flex-wrap: wrap; gap: 8px 10px; align-items: center; padding: 10px 16px; background: var(--violet); }
  #viewer .bar b { margin-right: auto; color: var(--lime); font-size: 16px; }
  #viewer button { background: transparent; color: var(--lime); border: 2px solid var(--lime); font-weight: 600; padding: 4px 12px; }
  #viewer button:focus-visible { outline: 3px solid #fff; outline-offset: 1px; }
  #viewer #close { background: var(--lime); color: var(--deep); }
  .stage { position: relative; min-height: 0; }
  .stage img { position: absolute; left: 50%; top: 50%; background: #fff; }
  [hidden] { display: none !important; }
</style>
</head>
<body>
<header>
  <div class="head">
    <h1>ScanMyBrother</h1>
    <div id="lang" role="group" aria-label="Sprache / Language">
      <button data-lang="de" lang="de" onclick="setLang('de')">Deutsch</button>
      <button data-lang="en" lang="en" onclick="setLang('en')">English</button>
    </div>
    <div class="now">
      <div id="status" role="status"></div>
      <button id="cancel" onclick="cancelScan()" data-t="cancel" hidden></button>
    </div>
  </div>
  <div class="lamp" id="lamp"><i></i></div>
</header>

<main>
<div class="notice" id="addressBox" hidden>
  <h2 data-t="addressTitle"></h2>
  <p data-t="addressText"></p>
  <form class="row" onsubmit="saveAddress(event)">
    <label><span data-t="address"></span>
      <input id="address" type="text" size="22" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="192.168.0.50"></label>
    <button class="main" data-t="save"></button>
    <button type="button" id="addressBack" onclick="editAddress(false)" data-t="back"></button>
  </form>
</div>

<div class="notice" id="zeroBox" hidden>
  <h2 data-t="zeroTitle"></h2>
  <p data-t="zeroText"></p>
  <div class="row">
    <button onclick="query()" data-t="zeroQuery"></button>
    <button class="main" onclick="scan('/scan', 'strip')" data-t="zeroScan"></button>
  </div>
  <div id="zeroAsk" hidden>
    <p><b data-t="zeroAsk"></b> <span data-t="zeroHint"></span></p>
    <div class="row">
      <button class="main" onclick="confirmZero(true)" data-t="zeroYes"></button>
      <button onclick="confirmZero(false)" data-t="zeroNo"></button>
    </div>
  </div>
</div>

<div class="row">
  <label><span data-t="mode"></span>
    <select id="mode" onchange="showFields()">
      <option value="color" data-t="color"></option>
      <option value="gray" data-t="gray"></option>
      <option value="bw" data-t="bw"></option>
    </select>
  </label>
  <label><span data-t="dpi"></span>
    <select id="dpi"><option value="100">100 dpi</option><option value="150">150 dpi</option><option value="200">200 dpi</option><option value="300">300 dpi</option><option value="600">600 dpi</option></select>
  </label>
  <label><span data-t="area"></span>
    <select id="kind" onchange="showFields()">
      <option value="full" data-t="full"></option>
      <option value="strip" data-t="strip"></option>
      <option value="custom" data-t="custom"></option>
    </select>
  </label>
  <fieldset>
    <legend data-t="rotate"></legend>
    <label class="check"><input id="rotate" type="checkbox" checked onchange="remember()"> <span data-t="glass"></span></label>
    <label class="check"><input id="rotateFeeder" type="checkbox" onchange="remember()"> <span data-t="feeder"></span></label>
  </fieldset>
</div>
<div class="row" id="custom" hidden>
  <label>X1<input id="x1" type="number" min="0" value="0"></label>
  <label>Y1<input id="y1" type="number" min="0" value="0"></label>
  <label>X2<input id="x2" type="number" min="0" value="816"></label>
  <label>Y2<input id="y2" type="number" min="0" value="200"></label>
  <span data-t="pixels"></span>
</div>

<div class="row">
  <button class="main" data-scan onclick="scan('/scan')" data-t="scan"></button>
  <button data-scan onclick="scan('/scan_add')" data-t="scanAdd"></button>
</div>
<p class="hint" data-t="feederHint"></p>
<div id="last" hidden>
  <img id="preview" alt="">
  <p><button onclick="location.href='/last.png'" data-t="saveImage"></button></p>
</div>

<section>
  <h2>PDF</h2>
  <div><span id="pdfStatus"></span> <span id="textStatus"></span></div>
  <p class="hint" id="editHint" data-t="editHint" hidden></p>
  <ol id="thumbs"></ol>
  <div class="row">
    <button class="main" id="pdf" onclick="savePdf()" data-t="pdf"></button>
    <button id="clear" onclick="edit('/pages/clear')" data-t="clear"></button>
  </div>
</section>
<section id="device">
  <h2>Scanner</h2>
  <div class="row"><span id="deviceAddress"></span> <button onclick="editAddress(true)" data-t="change"></button></div>
</section>
</main>

<dialog id="viewer" aria-labelledby="viewerTitle">
  <div class="bar">
    <b id="viewerTitle"></b>
    <button id="prev" onclick="showPage(shown - 1)" data-t="prev"></button>
    <button id="next" onclick="showPage(shown + 1)" data-t="next"></button>
    <button onclick="turn(pageList[shown].id, -90)" data-t="turnLeft"></button>
    <button onclick="turn(pageList[shown].id, 90)" data-t="turnRight"></button>
    <button id="removePage" onclick="edit('/pages/remove?id=' + pageList[shown].id)" data-t="removePage"></button>
    <button id="close" onclick="$('viewer').close()" data-t="close"></button>
  </div>
  <div class="stage"><img id="large" alt="" onload="fit()"></div>
</dialog>

<script>
const TEXT = {
  de: {
    cancel: 'Abbrechen',
    addressTitle: 'Welcher Scanner?',
    addressText: 'Trag die IP-Adresse deines Brother-Scanners ein. Du findest sie in der Geräteliste deines Routers oder im Netzwerkmenü des Scanners. Nach einem Wechsel wird der Nullpunkt neu geprüft.',
    address: 'Adresse', save: 'Speichern', back: 'Zurück', change: 'Ändern', addressSaved: 'Adresse gespeichert.',
    zeroTitle: 'Erst den Nullpunkt prüfen',
    zeroText: 'Leg ein bedrucktes Blatt auf das Glas und scanne den 5 cm langen Teststreifen. Größere Flächen sind bis zur Bestätigung gesperrt.',
    zeroQuery: '1. Gerät abfragen', zeroScan: '2. Teststreifen scannen',
    zeroAsk: 'Zeigt der Streifen die ersten oder letzten 5 cm des Blattes?', zeroHint: 'Etwas aus der Blattmitte wäre falsch.',
    zeroYes: 'Ja, beginnt an der Blattkante', zeroNo: 'Nein, Mitte des Blattes',
    mode: 'Farbmodus', color: 'Farbe', gray: 'Graustufen', bw: 'Schwarz-Weiß',
    dpi: 'Auflösung', area: 'Fläche', full: 'Ganze Fläche', strip: 'Teststreifen (5 cm)', custom: 'Eigener Bereich',
    rotate: 'Um 180° drehen', glass: 'Vom Glas', feeder: 'Aus dem Einzug',
    feederHint: 'Liegt Papier im Einzug, wird automatisch von dort gescannt. Mehrere Blätter kommen alle ins PDF.',
    pixels: 'Bildpunkte bei der gewählten Auflösung',
    scan: 'Scannen', scanAdd: 'Scannen und zum PDF hinzufügen',
    pdf: 'PDF sichern', clear: 'Alle Seiten verwerfen',
    editHint: 'Seite anklicken für die große Ansicht, ziehen zum Umsortieren.',
    prev: '‹ Zurück', next: 'Weiter ›', turnLeft: '↺ Links drehen', turnRight: '↻ Rechts drehen', removePage: 'Seite entfernen', close: 'Schließen',
    reading: n => n === 1 ? 'Der Text von 1 Seite wird noch erkannt ...' : `Der Text von ${n} Seiten wird noch erkannt ...`, read: 'Text erkannt.',
    naming: 'Lese den Text und suche einen passenden Namen ...',
    named: name => `Namensvorschlag: ${name}`, unnamed: 'Kein Name erkannt, bitte selbst einen eingeben.',
    turnShort: 'Seite nach rechts drehen', where: p => `Seite ${p.n} von ${p.of}`,
    saveImage: 'Bild sichern', preview: 'Letzter Scan',
    count: n => n === 0 ? 'Noch keine Seiten gesammelt.' : n === 1 ? '1 Seite gesammelt.' : `${n} Seiten gesammelt.`,
    ready: 'Bereit', asking: 'Frage das Gerät ab ...', connecting: 'Verbinde mit dem Scanner ...',
    line: p => p.sheet ? `Einzug, Blatt ${p.sheet}: Zeile ${p.lines}` : `Scanne: Zeile ${p.lines} von ${p.total}`,
    sheets: n => `${n} Blätter gescannt und zum PDF hinzugefügt.`,
    elsewhere: 'Der Scanner arbeitet gerade für ein anderes Fenster.',
    cancelling: 'Breche ab ...', done: 'Fertig.',
    limits: q => `Gerät antwortet: ${q.dpi_x} × ${q.dpi_y} dpi, ` + (q.source === 1 ? 'Papier liegt im Einzug.' : `Vorlagenglas, maximal ${q.max_x} × ${q.max_y} Bildpunkte (${q.width_mm} × ${q.height_mm} mm).`),
    zeroOk: 'Danke, die ganze Fläche ist jetzt freigegeben.',
    zeroBad: file => `Dann bitte nicht weiter scannen. Rohdaten: ${file}`,
    offline: 'Der lokale Server antwortet nicht. Bitte ScanMyBrother neu starten.',
  },
  en: {
    cancel: 'Cancel',
    addressTitle: 'Which scanner?',
    addressText: 'Enter the IP address of your Brother scanner. You can find it in the device list of your router or in the network menu of the scanner. After a change, the starting point is checked again.',
    address: 'Address', save: 'Save', back: 'Back', change: 'Change', addressSaved: 'Address saved.',
    zeroTitle: 'Check the starting point first',
    zeroText: 'Place a printed sheet on the glass and scan the 5 cm test strip. Larger areas stay locked until you confirm the result.',
    zeroQuery: '1. Query the device', zeroScan: '2. Scan the test strip',
    zeroAsk: 'Does the strip show the first or last 5 cm of the sheet?', zeroHint: 'Anything from the middle would be wrong.',
    zeroYes: 'Yes, it starts at the edge', zeroNo: 'No, it shows the middle',
    mode: 'Colour mode', color: 'Colour', gray: 'Greyscale', bw: 'Black and white',
    dpi: 'Resolution', area: 'Area', full: 'Full area', strip: 'Test strip (5 cm)', custom: 'Custom area',
    rotate: 'Rotate by 180°', glass: 'From the glass', feeder: 'From the feeder',
    feederHint: 'If there is paper in the feeder, it is scanned from there automatically. Several sheets all go into the PDF.',
    pixels: 'Pixels at the selected resolution',
    scan: 'Scan', scanAdd: 'Scan and add to PDF',
    pdf: 'Save PDF', clear: 'Discard all pages',
    editHint: 'Click a page to see it large, drag to change the order.',
    prev: '‹ Previous', next: 'Next ›', turnLeft: '↺ Rotate left', turnRight: '↻ Rotate right', removePage: 'Remove page', close: 'Close',
    reading: n => n === 1 ? 'Still reading the text of 1 page ...' : `Still reading the text of ${n} pages ...`, read: 'Text recognised.',
    naming: 'Reading the text and looking for a suitable name ...',
    named: name => `Suggested name: ${name}`, unnamed: 'No name recognised, please enter one yourself.',
    turnShort: 'Rotate page to the right', where: p => `Page ${p.n} of ${p.of}`,
    saveImage: 'Save image', preview: 'Latest scan',
    count: n => n === 0 ? 'No pages collected yet.' : n === 1 ? '1 page collected.' : `${n} pages collected.`,
    ready: 'Ready', asking: 'Querying the device ...', connecting: 'Connecting to the scanner ...',
    line: p => p.sheet ? `Feeder, sheet ${p.sheet}: line ${p.lines}` : `Scanning: line ${p.lines} of ${p.total}`,
    sheets: n => `${n} sheets scanned and added to the PDF.`,
    elsewhere: 'The scanner is busy with another window.',
    cancelling: 'Cancelling ...', done: 'Done.',
    limits: q => `Device reports ${q.dpi_x} × ${q.dpi_y} dpi, ` + (q.source === 1 ? 'there is paper in the feeder.' : `scanner glass, maximum ${q.max_x} × ${q.max_y} pixels (${q.width_mm} × ${q.height_mm} mm).`),
    zeroOk: 'Thanks, the full area is now unlocked.',
    zeroBad: file => `Please stop scanning for now. Raw data: ${file}`,
    offline: 'The local server is not responding. Please restart ScanMyBrother.',
  },
};
const $ = id => document.getElementById(id);
let lang = 'de', busy = false, elsewhere = false, zeroOk = false, pageList = [], shown = 0, dragged = null, unread = 0, canRead = false, saving = false, readTimer = 0, address = '', editing = false, stripFile = '', message = ['ready'];

/* Meldungen werden als Schluessel gemerkt, damit sie beim Umschalten mitwechseln.
   Fehler vom Server kommen gleich in beiden Sprachen: {de: ..., en: ...}. */
function t(key, value) { const e = TEXT[lang][key]; return typeof e === 'function' ? e(value) : e; }
function say(key, value, error) { message = [key, value, error]; showMessage(); }
function fail(e) {
  if (e.texts) say(e.texts, null, true); else say('offline', null, true);
}
function showMessage() {
  const [key, value, error] = message;
  $('status').textContent = typeof key === 'string' ? t(key, value) : key[lang];
  $('status').className = error ? 'error' : '';
}
function lamp(p) {
  $('lamp').className = p === 'wait' ? 'lamp wait' : p ? 'lamp go' : 'lamp';
  $('lamp').firstElementChild.style.transform = p === 'wait' ? '' : `scaleX(${p})`;
}
function setLang(next) {
  lang = next;
  try { localStorage.setItem('lang', lang); } catch (e) {}
  document.documentElement.lang = lang;
  document.querySelectorAll('[data-t]').forEach(e => { e.textContent = t(e.dataset.t); });
  document.querySelectorAll('[data-lang]').forEach(b => b.setAttribute('aria-pressed', b.dataset.lang === lang));
  $('preview').alt = t('preview');
  showPages(pageList);
  showMessage();
}
function showFields() {
  $('custom').hidden = $('kind').value !== 'custom';
  const high = $('dpi').querySelector('[value="600"]');   // Graustufen kann das Geraet nur bis 300 dpi
  high.disabled = $('mode').value === 'gray';
  if (high.disabled && $('dpi').value === '600') $('dpi').value = '300';
}

function render(state) {
  if (state) {
    zeroOk = state.zero_ok;
    stripFile = state.strip_file;
    const was = elsewhere;
    elsewhere = state.busy && !busy;   // z. B. Seite mitten im Scan neu geladen
    if (elsewhere) {
      say('elsewhere'); lamp('wait');
      setTimeout(() => refresh().catch(() => {}), 1000);
    } else if (was) { say('ready'); lamp(0); }
    address = state.scanner;
    const ask = editing || !address;
    $('addressBox').hidden = !ask;
    $('addressBack').hidden = !address;
    $('deviceAddress').textContent = address;
    $('device').hidden = ask;
    $('zeroBox').hidden = zeroOk || ask;
    if (!zeroOk && $('kind').value === 'full') $('kind').value = 'strip';
    showPages(state.pages);
    showReading(state);
  }
  document.querySelectorAll('[data-scan], #zeroBox button').forEach(b => { b.disabled = busy || elsewhere || !address; });
  $('cancel').hidden = !busy && !elsewhere;
  showFields();
}
/* Nur in der Mac-App: Seitenzahl (Rueckfrage vor dem Beenden) und Scanner-Adresse
   (loest die Netzwerk-Erlaubnis von macOS aus). */
function tellApp(name, value) {
  try { window.webkit.messageHandlers[name].postMessage(value); } catch (e) {}
}
/* Uebersicht der gesammelten Seiten, waechst auch waehrend eines Einzug-Scans. */
function showPages(list) {
  if (dragged) return;                      // nicht unter der Maus umbauen
  if (list.length !== pageList.length) tellApp('pages', list.length);
  pageList = list;
  const box = $('thumbs'), locked = busy || elsewhere;
  const old = new Map([...box.children].map(li => [+li.dataset.id, li]));
  list.forEach((page, i) => {
    const li = old.get(page.id) || newThumb(page.id);
    old.delete(page.id);
    if (box.children[i] !== li) box.insertBefore(li, box.children[i] || null);
    const label = t('where', {n: i + 1, of: list.length});
    li.draggable = !locked;
    li.querySelector('.open').setAttribute('aria-label', label);
    li.querySelector('img').style.transform = `rotate(${page.turn}deg)`;
    li.querySelector('.number').textContent = i + 1;
    const button = li.querySelector('button');
    button.title = t('turnShort'); button.setAttribute('aria-label', `${t('turnShort')}, ${label}`);
    button.disabled = locked;
  });
  old.forEach(li => li.remove());
  $('pdfStatus').textContent = t('count', list.length);
  $('editHint').hidden = !list.length;
  for (const id of ['pdf', 'clear']) $(id).disabled = !list.length || locked || saving;
  showReading();
  if ($('viewer').open) showPage(shown);
}
/* Die Texterkennung laeuft im Hintergrund weiter, auch nach dem Scan. */
function showReading(state) {
  if (state) { unread = state.unread; canRead = state.can_read; }
  $('textStatus').textContent = !canRead || !pageList.length ? '' : unread ? t('reading', unread) : t('read');
  clearTimeout(readTimer);
  if (unread && !busy) readTimer = setTimeout(() => refresh().catch(() => {}), 1000);
}
/* Vor dem Sichern den Text abwarten und einen Namen vorschlagen. Aendern laesst
   er sich im Sichern-Dialog der App. */
async function savePdf() {
  if (saving || busy) return;
  let name = '';
  if (canRead) {
    saving = true; showPages(pageList); say('naming'); lamp('wait');
    try {
      const result = await (await post('/pages/prepare')).json();
      name = result.name;
      unread = 0;          /* der Server hat auf alle Seiten gewartet */
      if (result.source) say('named', name); else say('unnamed');
    } catch (e) { fail(e); return; }
    finally { saving = false; lamp(0); showPages(pageList); }
  }
  location.href = '/pages/pdf?name=' + encodeURIComponent(name);
}
function newThumb(id) {
  const li = document.createElement('li');
  li.dataset.id = id;
  li.innerHTML = '<div class="open" role="button" tabindex="0"><img alt="" draggable="false"></div>' +
    '<div class="tools"><span class="number"></span><button>↻</button></div>';
  li.querySelector('img').src = '/pages/thumbnail?id=' + id;
  const open = li.querySelector('.open');
  open.onclick = () => openPage(id);
  open.onkeydown = e => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openPage(id); }
    const step = {ArrowLeft: -1, ArrowRight: 1}[e.key];
    if (step && e.altKey) { e.preventDefault(); shift(li, step); }   // Umsortieren ohne Maus
  };
  li.querySelector('button').onclick = () => turn(id, 90);
  return li;
}

/* Umsortieren: Die gezogene Seite rueckt schon beim Ziehen an ihren neuen Platz. */
$('thumbs').addEventListener('dragstart', e => {
  const li = e.target.closest && e.target.closest('li');
  if (!li || busy || elsewhere) { e.preventDefault(); return; }
  dragged = li;
  e.dataTransfer.effectAllowed = 'move';
  e.dataTransfer.setData('text/plain', '');
  setTimeout(() => li.classList.add('dragged'), 0);
});
$('thumbs').addEventListener('dragover', e => {
  if (!dragged) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  const over = e.target.closest('li');
  if (!over || over === dragged) return;
  const box = over.getBoundingClientRect(), items = [...$('thumbs').children];
  const forward = items.indexOf(dragged) < items.indexOf(over);
  // Erst ab der Mitte tauschen, sonst springen die Felder hin und her.
  const past = forward ? e.clientX > box.left + box.width / 3 : e.clientX < box.right - box.width / 3;
  if (past) over[forward ? 'after' : 'before'](dragged);
});
$('thumbs').addEventListener('drop', e => { if (dragged) e.preventDefault(); });
$('thumbs').addEventListener('dragend', () => {
  if (!dragged) return;
  dragged.classList.remove('dragged');
  dragged = null;
  saveOrder();
});
function saveOrder() {
  const ids = [...$('thumbs').children].map(li => +li.dataset.id);
  if (ids.join() !== pageList.map(p => p.id).join()) return edit('/pages/order?ids=' + ids);
}
async function shift(li, step) {
  const other = step < 0 ? li.previousElementSibling : li.nextElementSibling;
  if (!other || busy || elsewhere) return;
  other[step < 0 ? 'before' : 'after'](li);
  await saveOrder();
  li.querySelector('.open').focus();
}
function turn(id, by) { return edit(`/pages/turn?id=${id}&by=${by}`); }

/* Grosse Ansicht */
function openPage(id) {
  shown = pageList.findIndex(p => p.id === id);
  if (shown < 0) return;
  $('viewer').showModal();
  showPage(shown);
}
function showPage(n) {
  if (!pageList.length) { $('viewer').close(); return; }
  shown = Math.max(0, Math.min(n, pageList.length - 1));
  const page = pageList[shown], src = '/pages/image?id=' + page.id, img = $('large');
  $('viewerTitle').textContent = img.alt = t('where', {n: shown + 1, of: pageList.length});
  $('prev').disabled = shown === 0;
  $('next').disabled = shown === pageList.length - 1;
  if (img.getAttribute('src') !== src) { img.style.visibility = 'hidden'; img.src = src; } else fit();
}
function fit() {
  const img = $('large'), page = pageList[shown], stage = img.parentElement;
  if (!page || !img.naturalWidth) return;
  const aside = page.turn % 180 !== 0, w = img.naturalWidth, h = img.naturalHeight;
  const scale = Math.min((stage.clientWidth - 32) / (aside ? h : w), (stage.clientHeight - 32) / (aside ? w : h));
  img.style.width = w * scale + 'px';
  img.style.height = h * scale + 'px';
  img.style.transform = `translate(-50%, -50%) rotate(${page.turn}deg)`;
  img.style.visibility = '';
}
addEventListener('resize', () => { if ($('viewer').open) fit(); });
$('viewer').addEventListener('keydown', e => {
  if (e.key === 'ArrowLeft') showPage(shown - 1);
  if (e.key === 'ArrowRight') showPage(shown + 1);
});
$('viewer').addEventListener('close', () => { $('large').removeAttribute('src'); });

async function post(url) {
  const r = await fetch(url, {method: 'POST'});
  if (!r.ok) throw Object.assign(new Error(), {texts: await r.json().catch(() => null)});
  return r;
}
async function refresh() { render(await (await fetch('/state')).json()); }

async function run(work) {
  if (busy) return;
  busy = true; $('cancel').disabled = false; render(); lamp('wait');
  try { await work(); lamp(0); }
  catch (e) { lamp(0); fail(e); }
  finally { busy = false; await refresh().catch(() => render()); }
}

function query() {
  run(async () => {
    say('asking');
    say('limits', await (await post(`/query?dpi=${$('dpi').value}&mode=${$('mode').value}`)).json());
  });
}

function scan(url, kind) {
  run(async () => {
    kind = kind || $('kind').value;
    $('zeroAsk').hidden = true;
    say('connecting');
    const q = new URLSearchParams({mode: $('mode').value, dpi: $('dpi').value, area: kind,
      rotate: $('rotate').checked ? 1 : 0, rotate_feeder: $('rotateFeeder').checked ? 1 : 0});
    if (kind === 'custom') for (const k of ['x1', 'y1', 'x2', 'y2']) q.set(k, $(k).value || 0);
    let done = false;
    const timer = setInterval(async () => {
      try {
        const state = await (await fetch('/state')).json(), p = state.progress;
        if (done) return;
        showPages(state.pages); showReading(state);
        if (p.total && message[0] !== 'cancelling') { say('line', p); lamp(Math.min(1, p.lines / p.total) || 'wait'); }
      } catch (e) {}
    }, 600);
    let result;
    $('last').hidden = true;
    try { result = await (await post(url + '?' + q)).json(); }
    finally { done = true; clearInterval(timer); }
    if (result.sheets > 1) { say('sheets', result.sheets); return; }
    $('preview').src = '/preview.png?' + Date.now(); $('last').hidden = false;
    if (kind === 'strip' && !zeroOk) $('zeroAsk').hidden = false;
    say('done');
  });
}
function remember() {
  try { for (const id of ['rotate', 'rotateFeeder']) localStorage.setItem(id, $(id).checked ? 1 : 0); } catch (e) {}
}
async function editAddress(on) {
  editing = on;
  try { await refresh(); } catch (e) { fail(e); return; }
  if (on) { $('address').value = address; scrollTo(0, 0); $('address').focus(); }
}
async function saveAddress(event) {
  event.preventDefault();
  try {
    await post('/scanner?address=' + encodeURIComponent($('address').value));
    editing = false;
    await refresh();
    tellApp('scanner', address);
    say('addressSaved');
  } catch (e) { fail(e); }
}
async function cancelScan() {
  $('cancel').disabled = true;
  say('cancelling'); lamp('wait');
  try { await post('/cancel'); } catch (e) { fail(e); }
}
/* Eine Aenderung an den Seiten; danach gilt das PDF wieder als ungesichert. */
async function edit(url) {
  try { await post(url); await refresh(); tellApp('pages', pageList.length); }
  catch (e) { $('viewer').close(); fail(e); refresh().catch(() => {}); }
}
async function confirmZero(ok) {
  $('zeroAsk').hidden = true;
  if (!ok) { say('zeroBad', stripFile, true); return; }
  try {
    await post('/zero_ok'); await refresh();
    $('kind').value = 'full'; showFields();
    say('zeroOk');
  } catch (e) { fail(e); }
}

let first = (navigator.language || 'de').startsWith('de') ? 'de' : 'en';
try { first = TEXT[localStorage.getItem('lang')] ? localStorage.getItem('lang') : first; } catch (e) {}
try { for (const id of ['rotate', 'rotateFeeder']) if (localStorage.getItem(id)) $(id).checked = localStorage.getItem(id) === '1'; } catch (e) {}
setLang(first);
refresh().catch(fail);
</script>
</body>
</html>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, body, content_type="text/plain; charset=utf-8", status=200, headers=()):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=200):
        self._send(json.dumps(value), "application/json", status)

    def _attachment(self, body, content_type, suffix, name=""):
        name = (scan_text.clean_name(name) or time.strftime("scan-%Y%m%d-%H%M%S")) + "." + suffix
        plain = name.encode("ascii", "replace").decode("ascii").replace("?", "_")
        self._send(body, content_type, headers=[(
            "Content-Disposition", f'attachment; filename="{plain}"; '
            f"filename*=UTF-8''{urllib.parse.quote(name)}")])

    def _is_local(self):
        """Nur Aufrufe von der eigenen Seite zulassen, damit keine fremde
        Webseite im Browser einen Scan ausloesen oder Seiten lesen kann."""
        hosts = [f"localhost:{SERVER_PORT}", f"127.0.0.1:{SERVER_PORT}"]
        if self.headers.get("Host") not in hosts:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in ["http://" + h for h in hosts]

    def do_GET(self):
        if not self._is_local():
            return self._send("Nicht erlaubt.", status=403)
        url = urllib.parse.urlparse(self.path)
        path = url.path
        if path == "/":
            self._send(PAGE, "text/html; charset=utf-8")
        elif path == "/version":             # fuer den Launcher
            self._send(f"{BUILD} {'busy' if SCAN_LOCK.locked() else 'idle'}")
        elif path == "/state":
            self._json({"zero_ok": zero_confirmed(), "pages": [{"id": page["id"], "turn": page["turn"]}
                                  for page in list(PAGES)],
                        "unread": len(unread_pages()), "can_read": scan_text.can_read(),
                        "strip_file": STRIP_RAW_FILE, "scanner": SCANNER_IP,
                        "busy": SCAN_LOCK.locked(), "progress": dict(PROGRESS)})
        elif path in ("/last.png", "/preview.png"):
            png = LAST_SCAN["png"]
            if png is None:
                self._send("Nicht gefunden.", status=404)
            elif path == "/last.png":
                self._attachment(png, "image/png", "png")
            else:
                self._send(png, "image/png")
        elif path in ("/pages/thumbnail", "/pages/image"):
            try:
                page = find_page(url.query[len("id="):])
            except ScanError as e:
                return self._json(e.texts, 404)
            self._send(page["thumbnail"] if path.endswith("thumbnail") else page_image(page),
                       "image/png")
        elif path == "/pages/pdf":
            with PAGES_LOCK:
                pages = list(PAGES)
            if not pages:
                return self._json(ScanError("no_pages").texts, 400)
            name = urllib.parse.parse_qs(url.query).get("name", [""])[0]
            self._attachment(build_pdf(pages), "application/pdf", "pdf", name)
        else:
            self._send("Nicht gefunden.", status=404)

    def do_POST(self):
        if not self._is_local():
            return self._send("Nicht erlaubt.", status=403)
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        try:
            if url.path in ("/scan", "/scan_add"):
                self._scan(q, add=url.path == "/scan_add")
            elif url.path == "/query":
                self._json(run_query(*self._quality(q)).as_dict())
            elif url.path == "/cancel":
                CANCEL.set()
                self._send("OK")
            elif url.path == "/scanner":
                set_scanner(q.get("address", ""))
                self._send("OK")
            elif url.path == "/zero_ok":
                with open(ZERO_OK_FILE, "w") as f:
                    f.write(time.strftime("bestaetigt am %Y-%m-%d %H:%M:%S\n"))
                self._send("OK")
            elif url.path == "/pages/prepare":
                self._json(prepare_pdf())
            elif url.path == "/pages/turn":
                turn_page(q.get("id"), q.get("by"))
                self._send("OK")
            elif url.path == "/pages/remove":
                remove_page(q.get("id"))
                self._send("OK")
            elif url.path == "/pages/order":
                order_pages(q.get("ids", "").split(","))
                self._send("OK")
            elif url.path == "/pages/clear":
                with PAGES_LOCK:
                    PAGES.clear()
                self._send("OK")
            else:
                self._send("Nicht gefunden.", status=404)
        except (BrokenPipeError, ConnectionResetError) as e:
            log("Browser-Verbindung beendet:", e)
        except ScanError as e:
            log("Fehler:", e)
            self._json(e.texts, 409 if e.key == "running" else 500)
        except Exception as e:
            log("Unerwarteter Fehler:", type(e).__name__, e)
            self._json(ScanError("unexpected", e).texts, 500)

    @staticmethod
    def _quality(q):
        mode, dpi = q.get("mode", "color"), q.get("dpi", "100")
        if mode not in MODES:
            raise ScanError("bad_input", mode)
        if dpi not in ("100", "150", "200", "300", "600"):
            raise ScanError("bad_input", f"{dpi} dpi")
        dpi = int(dpi)
        return min(dpi, GRAY_MAX_DPI) if mode == "gray" else dpi, mode

    def _scan(self, q, add):
        kind = q.get("area", "strip")
        if kind not in ("full", "strip", "custom"):
            raise ScanError("bad_input", kind)
        corners = [q.get(k, "0") for k in ("x1", "y1", "x2", "y2")]
        try:
            custom = [int(v) for v in corners]
        except ValueError:
            raise ScanError("bad_input", ", ".join(corners))
        dpi, mode = self._quality(q)
        self._json(run_scan(mode, dpi, kind, custom, q.get("rotate") == "1",
                            q.get("rotate_feeder") == "1", add))


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def quit_with_app():
    """Die App haelt unsere Standardeingabe offen. Ist sie zu, wurde die App
    beendet (auch bei einem Absturz), dann hoert der Server ebenfalls auf."""
    # os.read statt sys.stdin: Ein in sys.stdin wartender Thread laesst Python
    # beim Beenden mit "Fatal Python error" abstuerzen.
    while os.read(0, 1024):
        pass
    os.kill(os.getpid(), signal.SIGTERM)


def main():
    global SERVER_PORT
    load_settings()
    try:
        server = Server(("127.0.0.1", SERVER_PORT), Handler)
    except OSError as e:
        log(f"Port {SERVER_PORT} ist nicht verfuegbar: {e}")
        if not IN_APP:
            sys.exit(1)
        server = Server(("127.0.0.1", 0), Handler)      # irgendein freier Port
        SERVER_PORT = server.server_address[1]

    def terminate(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGHUP, terminate)      # Terminalfenster geschlossen
    if IN_APP:
        print(f"READY {SERVER_PORT} {SCANNER_IP or '-'}", flush=True)
        threading.Thread(target=quit_with_app, daemon=True).start()
    if scan_text.can_read():
        threading.Thread(target=read_pages, daemon=True).start()
    with server:
        log(f"Laeuft auf http://localhost:{SERVER_PORT}  (Strg+C zum Beenden)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    # Nie mitten im Scan verschwinden: erst abbrechen und auslesen lassen.
    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, signal.SIG_IGN)
    CANCEL.set()
    SCAN_LOCK.acquire(timeout=30)
    log("beendet")


if __name__ == "__main__":
    main()
