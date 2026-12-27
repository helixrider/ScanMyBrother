#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Michael Massoth <https://helixrider.de>
#
# Nur fuer den Betrieb ohne App: Server im Terminal, Bedienung im Browser.
cd "$(dirname "$0")" || exit 1
clear
echo "ScanMyBrother laeuft: http://localhost:8765"
echo "Dieses Fenster offen lassen. Schliessen beendet den Scan-Server."
echo
exec python3 "$PWD/brother_scan_server.py"
