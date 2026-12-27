// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Michael Massoth <https://helixrider.de>
//
// Texterkennung mit Apples Vision, laeuft vollstaendig auf dem Mac.
// Aufruf: texterkennung <Drehung>   (0, 90, 180 oder 270 Grad im Uhrzeigersinn)
// Eingabe: Bild (PNG) ueber die Standardeingabe.
// Ausgabe: JSON, je Zeile eine Liste von Woertern [Text, x, y, Breite, Hoehe].
// Koordinaten 0..1 auf der gedrehten Seite, Ursprung unten links.

#import <Foundation/Foundation.h>
#import <ImageIO/ImageIO.h>
#import <Vision/Vision.h>

static NSArray *wordEntry(NSString *text, CGRect box) {
    return @[ text, @(box.origin.x), @(box.origin.y), @(box.size.width), @(box.size.height) ];
}

// Zerlegt eine erkannte Zeile an Leerzeichen, jedes Wort mit eigenem Rahmen.
static NSArray *wordsOf(VNRecognizedText *line, CGRect lineBox) {
    NSMutableArray *words = [NSMutableArray array];
    NSString *text = line.string;
    NSCharacterSet *blank = NSCharacterSet.whitespaceAndNewlineCharacterSet;
    NSUInteger start = 0;
    while (start < text.length) {
        NSRange rest = NSMakeRange(start, text.length - start);
        NSRange gap = [text rangeOfCharacterFromSet:blank options:0 range:rest];
        NSUInteger end = gap.location == NSNotFound ? text.length : gap.location;
        if (end > start) {
            NSRange range = NSMakeRange(start, end - start);
            VNRectangleObservation *box = [line boundingBoxForRange:range error:nil];
            if (box == nil) return @[ wordEntry(text, lineBox) ];
            [words addObject:wordEntry([text substringWithRange:range], box.boundingBox)];
        }
        start = gap.location == NSNotFound ? text.length : NSMaxRange(gap);
    }
    return words;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        int turn = argc > 1 ? atoi(argv[1]) : 0;
        CGImagePropertyOrientation orientation =
            turn == 90 ? kCGImagePropertyOrientationRight
            : turn == 180 ? kCGImagePropertyOrientationDown
            : turn == 270 ? kCGImagePropertyOrientationLeft
            : kCGImagePropertyOrientationUp;
        NSData *image = [NSFileHandle.fileHandleWithStandardInput readDataToEndOfFile];

        VNRecognizeTextRequest *request = [[VNRecognizeTextRequest alloc] init];
        request.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
        request.recognitionLanguages = @[ @"de-DE", @"en-US" ];
        request.usesLanguageCorrection = YES;

        VNImageRequestHandler *handler =
            [[VNImageRequestHandler alloc] initWithData:image orientation:orientation options:@{}];
        NSError *error = nil;
        if (![handler performRequests:@[ request ] error:&error]) {
            fprintf(stderr, "%s\n", error.localizedDescription.UTF8String);
            return 1;
        }

        NSMutableArray *lines = [NSMutableArray array];
        for (VNRecognizedTextObservation *observation in request.results) {
            VNRecognizedText *best = [observation topCandidates:1].firstObject;
            if (best != nil) [lines addObject:wordsOf(best, observation.boundingBox)];
        }
        NSData *json = [NSJSONSerialization dataWithJSONObject:lines options:0 error:&error];
        if (json == nil) {
            fprintf(stderr, "%s\n", error.localizedDescription.UTF8String);
            return 1;
        }
        [NSFileHandle.fileHandleWithStandardOutput writeData:json];
    }
    return 0;
}
