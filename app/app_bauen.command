#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Michael Massoth <https://helixrider.de>
#
# Baut ScanMyBrother.app und legt sie in den Ordner "Programme" im
# Benutzerordner (~/Applications). Per Doppelklick starten, auch nach jeder
# Aenderung am Quelltext. Zum Bauen ist Xcode noetig, zum Benutzen nicht.

cd "$(dirname "$0")" || exit 1
TARGET="$HOME/Applications/ScanMyBrother.app"
DATA="$HOME/Library/Application Support/ScanMyBrother"
WORK="$(mktemp -d)"
APP="$WORK/ScanMyBrother.app"
RESOURCES="$APP/Contents/Resources"
HELPERS="$APP/Contents/Helpers"
MACOS=12.3        # aeltestes unterstuetztes macOS, wie in Info.plist

# Eigenstaendiges Python fuer das App-Paket, mit fester Pruefsumme
PYTHON_RELEASE=20260718
PYTHON_VERSION=3.13.14
case "$(uname -m)" in
    arm64)  CPU=aarch64
            SUM=06469835e1b0f73bcdb6c498a1d60ce579cc43a980754490a6f1e30062f43850 ;;
    x86_64) CPU=x86_64
            SUM=93ec3863e3265ed87382a9216d2e973b47ab7ef330b496c0249bfc2bfc164cee ;;
esac
PYTHON_FILE="cpython-$PYTHON_VERSION+$PYTHON_RELEASE-$CPU-apple-darwin-install_only_stripped.tar.gz"
PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/$PYTHON_RELEASE/${PYTHON_FILE/+/%2B}"

stop() {
    echo
    echo "FEHLER: $1"
    rm -rf "$WORK"
    exit 1
}

echo "Baue ScanMyBrother ..."
[ -n "$SUM" ] || stop "Unbekannter Prozessor: $(uname -m)"
xcrun --find clang >/dev/null 2>&1 || stop "Kein Compiler gefunden. Bitte im Terminal ausfuehren: xcode-select --install"
mkdir -p "$APP/Contents/MacOS" "$RESOURCES" "$HELPERS" cache || stop "Arbeitsordner nicht beschreibbar."

# --- Python: einmal laden, danach aus app/cache
right_sum() { [ "$(shasum -a 256 "$1" 2>/dev/null | cut -d' ' -f1)" = "$SUM" ]; }
if ! right_sum "cache/$PYTHON_FILE"; then
    echo "Lade Python $PYTHON_VERSION (25 MB, nur beim ersten Mal) ..."
    curl -fL --retry 2 --progress-bar -o "$WORK/python.tar.gz" "$PYTHON_URL" \
        || stop "Python liess sich nicht laden. Besteht eine Internetverbindung?"
    right_sum "$WORK/python.tar.gz" || stop "Pruefsumme von Python stimmt nicht, Datei verworfen."
    mv "$WORK/python.tar.gz" "cache/$PYTHON_FILE" || stop "Ordner app/cache nicht beschreibbar."
fi
tar -xzf "cache/$PYTHON_FILE" -C "$RESOURCES" || stop "Python liess sich nicht auspacken."
PYTHON="$RESOURCES/python/bin/python3"
# Was der Scan-Server nicht braucht: Fensterbausteine, Paketverwaltung, Entwicklerteile
(
    cd "$RESOURCES/python" || exit 1
    find bin -mindepth 1 ! -name python3 ! -name python3.13 -exec rm -rf {} +
    rm -rf include share
    find lib -mindepth 1 -maxdepth 1 ! -name python3.13 -exec rm -rf {} +
    cd lib/python3.13 || exit 1
    rm -rf config-* ensurepip idlelib lib-dynload/_tkinter* pydoc_data site-packages/* \
        test tkinter turtle.py turtledemo _pyrepl
) || stop "Python hat einen unerwarteten Aufbau."

# --- Programme
xcrun clang -fobjc-arc -O2 -Wall -mmacosx-version-min=$MACOS \
    -framework Cocoa -framework WebKit \
    -o "$APP/Contents/MacOS/ScanMyBrother" main.m || stop "Das Programm liess sich nicht uebersetzen (Meldungen oben)."
xcrun clang -fobjc-arc -O2 -Wall -mmacosx-version-min=$MACOS \
    -framework Foundation -framework Vision -framework ImageIO -framework CoreGraphics \
    -o "$HELPERS/texterkennung" texterkennung.m || stop "Die Texterkennung liess sich nicht uebersetzen (Meldungen oben)."

# Das Sprachmodell braucht ein aktuelles Xcode. Ohne geht es auch, dann
# entstehen die Dateinamen nach festen Regeln.
build_model() {
    xcrun swiftc -O -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macos$MACOS" "$@" \
        -o "$HELPERS/namensvorschlag" namensvorschlag.swift
}
if build_model -D DOCUMENT_GUARDRAILS 2>"$WORK/swift.txt" || build_model 2>"$WORK/swift.txt"; then
    if otool -L "$HELPERS/namensvorschlag" | grep -q FoundationModels; then
        echo "Sprachmodell: eingebaut"
    else
        echo "Sprachmodell: von diesem Xcode nicht unterstuetzt, Dateinamen nach festen Regeln"
        rm -f "$HELPERS/namensvorschlag"
    fi
else
    cat "$WORK/swift.txt"
    echo "Sprachmodell: liess sich nicht uebersetzen (Meldungen oben), Dateinamen nach festen Regeln"
    rm -f "$HELPERS/namensvorschlag"
fi

# --- Uebrige Dateien
cp Info.plist "$APP/Contents/Info.plist" || stop "Info.plist fehlt."
cp AppIcon.icns ../LICENSE ../brother_scan_server.py ../scan_text.py "$RESOURCES/" || stop "Eine Projektdatei fehlt."
for script in brother_scan_server.py scan_text.py; do
    "$PYTHON" -I -B -c 'import ast, sys; ast.parse(open(sys.argv[1], encoding="utf-8").read())' \
        "$RESOURCES/$script" || stop "$script enthaelt einen Fehler."
done
# Vorab uebersetzen, denn im signierten Paket darf spaeter nichts entstehen
"$PYTHON" -I -m compileall -q --invalidation-mode unchecked-hash "$RESOURCES/python/lib" \
    || stop "Python liess sich nicht vorbereiten."

xattr -cr "$APP"
for helper in "$HELPERS"/*; do
    codesign --force --sign - "$helper" || stop "Ein Hilfsprogramm liess sich nicht signieren."
done
codesign --force --sign - "$APP" || stop "Die App liess sich nicht signieren."
codesign --verify --strict "$APP" || stop "Die Signatur der App ist ungueltig."

# --- Einsetzen. Eine laufende Fassung bricht einen Scan dabei sauber ab.
if pkill -x ScanMyBrother; then sleep 2; fi

mkdir -p "$HOME/Applications" "$DATA" || stop "Zielordner nicht beschreibbar."
if [ -e "$TARGET" ]; then
    grep -q "de.helixrider.scanmybrother" "$TARGET/Contents/Info.plist" 2>/dev/null \
        || stop "$TARGET gehoert nicht zu diesem Projekt und bleibt unveraendert."
    rm -rf "$TARGET"
fi
mv "$APP" "$TARGET" || stop "Die App liess sich nicht nach ~/Applications legen."
rm -rf "$WORK"

# Einstellungen aus dem Projektordner uebernehmen, falls die App noch keine hat
for name in einstellungen.json nullpunkt_ok; do
    if [ -f "../$name" ] && [ ! -e "$DATA/$name" ]; then cp "../$name" "$DATA/"; fi
done

open "$TARGET"
echo "Fertig: $TARGET"
echo "Dieses Fenster kann geschlossen werden, die App braucht es nicht."
