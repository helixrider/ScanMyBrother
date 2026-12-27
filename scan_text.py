# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Michael Massoth <https://helixrider.de>
"""
Text in gescannten Seiten: erkennen, unsichtbar ins PDF legen und daraus einen
Dateinamen vorschlagen.

Texterkennung und Sprachmodell gehoeren zu macOS. Zwei kleine Hilfsprogramme aus
dem App-Paket sprechen sie an (texterkennung.m, namensvorschlag.swift). Alles
bleibt auf diesem Rechner. Ohne App fehlen die Hilfsprogramme, dann gibt es
weder Text noch Vorschlaege, der Rest funktioniert wie sonst.
"""

import datetime
import json
import os
import re
import subprocess

TOOLS_DIR = os.environ.get("SCANMYBROTHER_TOOLS", "")
READ_TIMEOUT = 90        # Sekunden je Seite
NAME_TIMEOUT = 45        # Sekunden fuer das Sprachmodell (laedt beim ersten Mal)
MODEL_CHARACTERS = 5000  # das Modell verarbeitet nur kurze Texte


def tool(name):
    path = os.path.join(TOOLS_DIR, name)
    return path if TOOLS_DIR and os.access(path, os.X_OK) else None


def can_read():
    return tool("texterkennung") is not None


# ---------------------------------------------------------------- Texterkennung

def read_page(png, turn, log):
    """Text einer Seite als Liste von Zeilen, jede Zeile eine Liste von Woertern
    [Text, x, y, Breite, Hoehe]. Koordinaten 0..1 auf der aufrecht gedrehten
    Seite, Ursprung unten links."""
    try:
        done = subprocess.run([tool("texterkennung"), str(turn)], input=png,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=READ_TIMEOUT)
        if done.returncode:
            raise ValueError(done.stderr.decode("utf-8", "replace").strip()[:300])
        lines = []
        for line in json.loads(done.stdout):
            words = [[str(w[0]), *(float(v) for v in w[1:5])] for w in line if w[0].strip()]
            if words:
                lines.append(words)
        return lines
    except (OSError, ValueError, TypeError, IndexError, subprocess.SubprocessError) as e:
        log("Texterkennung fehlgeschlagen:", e)
        return []


def plain_text(lines):
    return "\n".join(" ".join(word[0] for word in line) for line in lines)


# ---------------------------------------------------------------- Text im PDF

PDF_FONT = ("<< /Type /Font /Subtype /Type1 /BaseFont /Courier "
            "/Encoding /WinAnsiEncoding >>")
COURIER_WIDTH = 0.6      # jedes Zeichen ist 0,6 Schriftgroessen breit


def pdf_text(lines, turn, width, height):
    """PDF-Befehle fuer unsichtbaren Text (Font /F0) genau ueber dem Bild.

    width, height: Seite in Punkten, ungedreht. Die Koordinaten der Woerter
    gelten fuer die gedreht angezeigte Seite und werden hier zurueckgerechnet."""
    shown_w, shown_h = (height, width) if turn % 180 else (width, height)
    matrix, place = {
        0: ("1 0 0 1", lambda x, y: (x, y)),
        90: ("0 1 -1 0", lambda x, y: (width - y, x)),
        180: ("-1 0 0 -1", lambda x, y: (width - x, height - y)),
        270: ("0 -1 1 0", lambda x, y: (y, height - x)),
    }[turn]
    out = ["BT 3 Tr"]
    for line in lines:
        for text, x, y, w, h in line:
            data = text.encode("cp1252", "replace")
            size = max(1.0, h * shown_h * 0.85)
            stretch = 100 * w * shown_w / (COURIER_WIDTH * size * len(data))
            px, py = place(x * shown_w, (y + 0.2 * h) * shown_h)
            escaped = re.sub(rb"([\\()])", rb"\\\1", data).decode("latin-1")
            out.append(f"{matrix} {px:.2f} {py:.2f} Tm /F0 {size:.2f} Tf "
                       f"{max(1.0, stretch):.1f} Tz ({escaped} ) Tj")
    out.append("ET")
    return "\n".join(out).encode("latin-1")


# ---------------------------------------------------------------- Dateiname

MONTHS = {name: number for number, names in enumerate((
    "januar jan january", "februar feb february", "märz mrz mar march",
    "april apr", "mai may", "juni jun june", "juli jul july", "august aug",
    "september sep sept", "oktober okt oct october", "november nov",
    "dezember dez dec december"), 1) for name in names.split()}
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))

DATES = [
    (r"(?<![\d.])(\d{1,2})\s?\.\s?(\d{1,2})\s?\.\s?(\d{4}|\d{2})(?![\d.]*\d)", "dmy"),
    (r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)", "ymd"),
    (rf"(?<!\d)(\d{{1,2}})\.?\s+({MONTH})\.?\s+(\d{{4}})(?!\d)", "dmy"),
    (rf"\b({MONTH})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})(?!\d)", "mdy"),
]

# Was unmittelbar vor einem Datum fuer oder gegen das Dokumentdatum spricht.
GOOD_DATE = re.compile(r"(datum|date|\bvom|\bden|,)\W*$", re.I)
BAD_DATE = re.compile(r"\b(geb|geboren|geburt\w*|birth|fällig\w*|zahlbar|\bbis|due|gültig|seit|"
                      r"ab|zeitraum|lieferdatum|leistungsdatum)\W*(am|zum|bis|date|den)?\W*$", re.I)

# Bei Woertern mit * zaehlen auch Zusammensetzungen wie "Stromrechnung".
KINDS = """*Rechnung *Abrechnung *Mahnung Zahlungserinnerung Gutschrift Lieferschein
Auftragsbestätigung Bestellung Bestellbestätigung Kostenvoranschlag Angebot Quittung
Kassenbon *Kontoauszug *Vertrag Versicherungsschein Kündigung *Bescheid *Bescheinigung
*Zeugnis Arztbrief Befund Rezept Überweisung Einladung Garantieschein *Antrag Vollmacht
Protokoll Invoice Receipt Contract Agreement Quotation Reminder Certificate""".split()

LEGAL_FORM = re.compile(r"\s*\b(gGmbH|GmbH( & Co\.? KG)?|AG|KG|OHG|UG|GbR|SE|Ltd\.?|Inc\.?|"
                        r"e\. ?K\.|e\. ?V\.)(?=\W|$).*", re.S)


def find_dates(text):
    """Alle plausiblen Daten als [(Bewertung, Position, Datum)], bestes zuerst."""
    found = []
    latest = datetime.date.today().replace(day=1) + datetime.timedelta(days=62)
    for pattern, order in DATES:
        for match in re.finditer(pattern, text, re.I):
            part = dict(zip(order, match.groups()))
            month = MONTHS.get(part["m"].lower()) or int(part["m"])
            year = int(part["y"]) + (2000 if len(part["y"]) == 2 else 0)
            try:
                date = datetime.date(year, month, int(part["d"]))
            except ValueError:
                continue
            if not datetime.date(1950, 1, 1) <= date <= latest:
                continue
            before = text[max(0, match.start() - 30):match.start()]
            score = 2 if BAD_DATE.search(before) else 0 if GOOD_DATE.search(before) else 1
            found.append((score, match.start(), date))
    return sorted(found)


def show_date(date):
    return f"{date.day}.{date.month}.{date.year}"


def clean_name(name):
    """Als Dateiname taugliche Fassung, ohne Endung. Leer, wenn nichts bleibt."""
    name = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .,;-–_'„“”")
    if len(name) > 90:
        name = name[:90].rsplit(" ", 1)[0]
    return name


def tidy_word(word):
    return word.capitalize() if word.isupper() else word[:1].upper() + word[1:]


def name_by_rules(text):
    """Dokumentart und Betreff oder Absender anhand fester Muster."""
    first = None
    for kind in KINDS:
        prefix = r"\w*" if kind.startswith("*") else ""
        match = re.search(rf"\b{prefix}{kind.lstrip('*')}\b", text, re.I)
        if match and (first is None or match.start() < first.start()):
            first = match
    kind = tidy_word(first.group()) if first else ""

    topic = ""
    subject = re.search(r"^\W*(?:betreff|betr\.|subject)\s*:?[ \t]*(\S.*)$", text, re.I | re.M)
    if subject:
        topic = subject.group(1)
    else:
        for line in text.split("\n"):
            for part in re.split(r"\s[·•|–-]\s|,", line):
                if LEGAL_FORM.search(part):
                    topic = LEGAL_FORM.sub("", part)
                    break
            if topic:
                break
    for pattern, _ in DATES:
        topic = re.sub(pattern, "", topic, flags=re.I)
    topic = " ".join(clean_name(topic).split()[:6])
    if kind and kind.lower() in topic.lower():
        return topic
    return f"{kind} {topic}".strip()


def name_by_model(text, dates, log):
    """Fragt Apples lokales Sprachmodell. Liefert (Titel, Datum oder None) oder
    None, wenn es nicht verfuegbar ist oder nichts Brauchbares antwortet."""
    if not tool("namensvorschlag"):
        return None
    try:
        done = subprocess.run([tool("namensvorschlag")],
                              input=text[:MODEL_CHARACTERS].encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=NAME_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        log("Sprachmodell nicht nutzbar:", type(e).__name__)
        return None
    if done.returncode:
        log("Sprachmodell nicht nutzbar:", done.stderr.decode("utf-8", "replace").strip()[:200])
        return None
    answer = done.stdout.decode("utf-8", "replace")
    title = re.search(r"^\W*(?:Titel|Title)\W*:\W*(.+)$", answer, re.I | re.M)
    if not title:
        log("Sprachmodell: Antwort ohne Titel")
        return None
    title = title.group(1)
    for pattern, _ in DATES:
        title = re.sub(pattern, "", title, flags=re.I)
    title = clean_name(re.sub(r"\.pdf\b", "", title, flags=re.I))
    title = re.sub(r"\s+(vom|den|am|from|of)$", "", " ".join(title.split()[:8]))
    # Erfundenes aussortieren: Mindestens ein Wort muss im Dokument vorkommen.
    lower = text.lower()
    if not any(len(w) > 3 and w.lower()[:6] in lower for w in re.findall(r"\w+", title)):
        log("Sprachmodell: Titel passt nicht zum Text")
        return None
    # Das Datum zaehlt nur, wenn es wirklich im Dokument steht.
    given = [date for _, _, date in find_dates(
        "\n".join(re.findall(r"^\W*(?:Datum|Date)\W*:(.*)$", answer, re.I | re.M)))]
    known = {date for _, _, date in dates}
    return title, next((date for date in given if date in known), None)


def suggest_name(text, log):
    """Dateiname ohne Endung und Herkunft: "model", "rules" oder ""."""
    if len(re.findall(r"\w{3,}", text)) < 3:
        return "", ""
    dates = find_dates(text)
    date = dates[0][2] if dates else None
    source = "model"
    answer = name_by_model(text, dates, log)
    if answer:
        title, chosen = answer
        date = chosen or date
    else:
        title, source = name_by_rules(text), "rules"
    if not title:
        return "", ""
    return clean_name(f"{title} {show_date(date)}" if date else title), source
