# ScanMyBrother

A small native macOS app that scans over the network with a **Brother DCP-7045N**, without any Brother driver. It speaks the scanner's own protocol on TCP port 54921.

*Deutsche Dokumentation: [DOKUMENTATION.md](DOKUMENTATION.md)*

**Video (45 s):** [English](ScanMyBrother-Video-EN.mp4) | [Deutsch](ScanMyBrother-Video.mp4)

- Colour, greyscale and black-and-white scans, up to 600 dpi (greyscale up to 300 dpi)
- Flatbed and document feeder: paper in the feeder is detected, and several sheets are scanned one after the other into one PDF
- Save single scans as PNG or collect several pages into one PDF
- Before saving, view the pages large, rotate them, change their order by drag and drop or remove them
- Text recognition on your Mac: saved PDFs are searchable, and the app suggests a file name such as "Rechnung Autoreparatur 13.6.2026"
- Interface in English and German
- Nothing else to install: the app brings its own Python

## Status

Tested with one device only, a Brother DCP-7045N, using both the flatbed and the document feeder. Other Brother scanners from the same period may speak the same protocol, but that is unverified. Text recognition is set up for German and English documents. USB is not supported.

**Use at your own risk.** A wrong scan area can drive the carriage against its mechanical stop. For a new scanner the app therefore only allows a 5 cm test strip until you confirm that it starts at the edge of the sheet. If you hear rattling, press *Cancel* right away.

## Install

You need macOS 12.3 or later. Building also needs Apple's command line tools (`xcode-select --install`) and, the first time, an internet connection to download Python (25 MB, checked against a fixed checksum). The finished app needs neither.

1. Download or clone this repository.
2. Double-click `app/app_bauen.command`. It builds the app, puts it into `~/Applications` and opens it.
3. Allow access to the local network when macOS asks.
4. Enter the IP address of your scanner and follow the test strip check.

If macOS refuses to open the downloaded script, run it in Terminal instead: `bash app/app_bauen.command`.

To run it without the app, start `python3 brother_scan_server.py` in Terminal and open <http://localhost:8765>. This needs Python 3.9 or later and has no text recognition.

## Files

| File | Purpose |
|---|---|
| `brother_scan_server.py` | Scan protocol, PNG and PDF output, user interface |
| `scan_text.py` | Invisible text layer in the PDF, file name suggestions |
| `app/main.m` | App window, starts the Python part in the background |
| `app/texterkennung.m` | Text recognition with Apple's Vision |
| `app/namensvorschlag.swift` | Asks Apple's on-device language model for a name |
| `app/app_bauen.command` | Build script |
| `server_starten.command` | Runs without the app, in Terminal and browser |
| `DOKUMENTATION.md` | Protocol notes and details (German) |

The app keeps its settings and log in `~/Library/Application Support/ScanMyBrother`. Scans are only sent between your scanner and your Mac.

## Text recognition and file names

Both run entirely on your Mac. Text is recognised with Apple's Vision framework. For the file name the app asks Apple's on-device language model. That needs macOS 26 or later, Apple Intelligence turned on, and a recent Xcode when building. Without it, fixed rules look for the document type, subject or sender, and date. You can always change the name in the save dialog.

## Based on

ScanMyBrother builds on what others have found out about the scan protocol. Thank you!

| Project | By | Licence stated there |
|---|---|---|
| [brscan3 0.2.11](https://github.com/illwieckz/debian_copyist_brother/tree/master/material/sources/brscan3-src-0.2.11-5/brscan), Linux driver | Brother Industries, Ltd. | GPL v2 or later in the source headers, plus Brother's own licence in the package |
| [brother-mfc](http://brother-mfc.sourceforge.net/network.html), protocol notes | Ruud, Franklin and Dmitri | none |
| [mfc7400c](https://github.com/davidar/mfc7400c) | David A. Roberts | none for his own code |
| [brother2](https://github.com/jmesmon/brother2) | Cody P. Schafer | none for the project, one file under GPL |
| [mfc-7820n](https://github.com/corsmith/mfc-7820n) | Corey Smith, Andrea Maugeri | none |
| [brscan-mac](https://github.com/yowmamasita/brscan-mac) | Ben Sarmiento | MIT |

No program code was taken from these projects and none of them is included here. Their documentation and source code were read to learn the commands, their order and the data format.

The app contains [Python](https://www.python.org) (Python Software Foundation License) in the build by [python-build-standalone](https://github.com/astral-sh/python-build-standalone). If you pass on the built app, the licences of Python and of the libraries built into it apply as well. They are listed in that project's documentation.

## Licence

Copyright (C) 2026 Michael Massoth, [helixrider.de](https://helixrider.de)

GNU General Public License, version 3 or later, see [LICENSE](LICENSE). This program comes with absolutely no warranty.

The music in the two videos, "MiniHouse" by helixrider (Michael Massoth), is not covered by this licence. All rights reserved.

This is an unofficial project and not affiliated with Brother. Brother is a trademark of Brother Industries, Ltd.
