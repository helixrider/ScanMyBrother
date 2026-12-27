// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Michael Massoth <https://helixrider.de>
//
// Fragt Apples Sprachmodell auf dem Mac nach Titel und Datum eines Dokuments.
// Eingabe: erkannter Text ueber die Standardeingabe.
// Ausgabe: zwei Zeilen, "Titel: ..." und "Datum: ...".
// Ist das Modell nicht verfuegbar, endet das Programm mit einem Fehlercode, und
// scan_text.py bildet den Namen nach festen Regeln.

import Foundation
#if canImport(FoundationModels)
import FoundationModels
#endif

func stop(_ reason: String) -> Never {
    FileHandle.standardError.write((reason + "\n").data(using: .utf8)!)
    exit(1)
}

let instructions = """
    Du benennst gescannte Dokumente für die Ablage. Du bekommst den Text eines \
    Dokuments, der Erkennungsfehler enthalten kann.
    Antworte mit genau zwei Zeilen:
    Titel: Art des Dokuments und worum es geht, 2 bis 5 Wörter, ohne Datum, ohne Nummern
    Datum: Datum des Dokuments als TT.MM.JJJJ, oder ein Minus, wenn keines erkennbar ist
    Schreibe den Titel in der Sprache des Dokuments. Verwende nur, was im Text steht. \
    Nimm als Datum das Ausstellungsdatum, nicht Fälligkeit, Lieferung oder Geburtstag.
    Beispiel:
    Titel: Rechnung Autoreparatur
    Datum: 13.06.2026
    """

@main
struct NameSuggestion {
    static func main() async {
        let input = FileHandle.standardInput.readDataToEndOfFile()
        guard let text = String(data: input, encoding: .utf8), !text.isEmpty else {
            stop("kein Text")
        }
        #if canImport(FoundationModels)
        if #available(macOS 26.0, *) {
            await ask(text)
        } else {
            stop("benoetigt macOS 26")
        }
        #else
        stop("ohne Sprachmodell gebaut")
        #endif
    }

    #if canImport(FoundationModels)
    @available(macOS 26.0, *)
    static func ask(_ text: String) async {
        #if DOCUMENT_GUARDRAILS
        // Dokumente zu benennen ist eine Umformung vorhandener Texte. Mit der
        // normalen Einstellung lehnt das Modell z. B. Arztbriefe eher ab.
        let model = SystemLanguageModel(guardrails: .permissiveContentTransformations)
        #else
        let model = SystemLanguageModel.default
        #endif
        guard case .available = model.availability else {
            stop("nicht verfuegbar: \(model.availability)")
        }
        let session = LanguageModelSession(model: model, instructions: instructions)
        do {
            let answer = try await session.respond(
                to: "Text des Dokuments:\n\n" + text,
                options: GenerationOptions(temperature: 0.1))
            print(answer.content)
        } catch {
            stop("\(error)")
        }
    }
    #endif
}
