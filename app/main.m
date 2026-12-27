// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Michael Massoth <https://helixrider.de>
//
// ScanMyBrother -- Mac-App: zeigt die Scan-Oberflaeche in einem eigenen Fenster
// und startet dafuer im Hintergrund brother_scan_server.py aus dem App-Paket.
//
// Gebaut wird mit app_bauen.command. Programm und Python-Teil sind getrennt:
// Protokoll, Bilder und Oberflaeche stecken vollstaendig im Python-Skript.

#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>
#import <arpa/inet.h>
#import <fcntl.h>
#import <sys/socket.h>
#import <unistd.h>

static NSString *const kPort = @"8766";     // fest, damit die Seite ihre Einstellungen behaelt

static NSString *L(NSString *german, NSString *english) {
    return [NSLocale.preferredLanguages.firstObject hasPrefix:@"de"] ? german : english;
}

@interface AppDelegate : NSObject <NSApplicationDelegate, NSWindowDelegate,
                                   WKNavigationDelegate, WKDownloadDelegate,
                                   WKScriptMessageHandler>
@property (strong) NSWindow *window;
@property (strong) WKWebView *web;
@property (strong) NSTask *server;
@property (strong) NSPipe *serverInput;     // bleibt offen, solange die App laeuft
@property (strong) NSPipe *serverOutput;
@property (strong) NSMutableString *received;
@property (copy) NSString *dataFolder;
@property (assign) BOOL ready;
@property (assign) BOOL quitting;
@property (assign) BOOL saveCancelled;
@property (assign) NSInteger unsavedPages;
@end

@implementation AppDelegate

#pragma mark Start

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [self buildMenu];
    [self buildWindow];
    [self startServer];
}

- (void)buildWindow {
    self.window = [[NSWindow alloc]
        initWithContentRect:NSMakeRect(0, 0, 860, 900)
                  styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                            NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable
                    backing:NSBackingStoreBuffered
                      defer:NO];
    self.window.title = @"ScanMyBrother";
    self.window.releasedWhenClosed = NO;
    self.window.delegate = self;
    self.window.contentMinSize = NSMakeSize(420, 480);
    // Titelleiste in der Farbe der Kopfzeile (#4a1fd6), damit beides eine Flaeche ist.
    self.window.titlebarAppearsTransparent = YES;
    self.window.titleVisibility = NSWindowTitleHidden;
    self.window.backgroundColor = [NSColor colorWithSRGBRed:0x4a / 255.0
                                                      green:0x1f / 255.0
                                                       blue:0xd6 / 255.0
                                                      alpha:1];

    // Die Seite meldet jede Aenderung an den gesammelten PDF-Seiten und eine
    // neue Scanner-Adresse.
    WKWebViewConfiguration *configuration = [[WKWebViewConfiguration alloc] init];
    [configuration.userContentController addScriptMessageHandler:self name:@"pages"];
    [configuration.userContentController addScriptMessageHandler:self name:@"scanner"];
    self.web = [[WKWebView alloc] initWithFrame:self.window.contentView.bounds
                                  configuration:configuration];
    self.web.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    self.web.navigationDelegate = self;
    [self.window.contentView addSubview:self.web];

    [self.window center];
    [self.window setFrameAutosaveName:@"ScanFenster"];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)startServer {
    NSFileManager *files = NSFileManager.defaultManager;
    NSString *support = NSSearchPathForDirectoriesInDomains(
        NSApplicationSupportDirectory, NSUserDomainMask, YES).firstObject;
    self.dataFolder = [support stringByAppendingPathComponent:@"ScanMyBrother"];
    [files createDirectoryAtPath:self.dataFolder
     withIntermediateDirectories:YES attributes:nil error:nil];

    NSString *script = [NSBundle.mainBundle pathForResource:@"brother_scan_server" ofType:@"py"];
    // Eigenes Python im App-Paket, damit nichts installiert sein muss.
    NSString *python = [NSBundle.mainBundle.resourcePath
        stringByAppendingPathComponent:@"python/bin/python3"];
    if (script == nil || ![files isExecutableFileAtPath:python]) {
        [self failWith:L(@"Die App ist unvollständig. Bitte neu installieren oder neu bauen.",
                         @"The app is incomplete. Please install or build it again.")];
        return;
    }

    NSMutableDictionary *environment = [NSProcessInfo.processInfo.environment mutableCopy];
    environment[@"SCANMYBROTHER_APP"] = @"1";
    environment[@"SCANMYBROTHER_PORT"] = kPort;
    environment[@"SCANMYBROTHER_DATA"] = self.dataFolder;
    environment[@"SCANMYBROTHER_TOOLS"] = [NSBundle.mainBundle.bundlePath
        stringByAppendingPathComponent:@"Contents/Helpers"];

    self.received = [NSMutableString string];
    self.serverInput = [NSPipe pipe];
    self.serverOutput = [NSPipe pipe];
    self.server = [[NSTask alloc] init];
    self.server.executableURL = [NSURL fileURLWithPath:python];
    // -E -s: fremde Python-Einstellungen ignorieren. -B: nichts ins App-Paket
    // schreiben, sonst wird seine Signatur ungueltig.
    self.server.arguments = @[ @"-E", @"-s", @"-B", @"-u", @"-X", @"utf8", script ];
    self.server.environment = environment;
    self.server.standardInput = self.serverInput;
    self.server.standardOutput = self.serverOutput;
    // Auch unerwartete Python-Meldungen gehoeren ins Log.
    NSString *logFile = [self.dataFolder stringByAppendingPathComponent:@"brother_scan_server.log"];
    if (![files fileExistsAtPath:logFile]) [files createFileAtPath:logFile contents:nil attributes:nil];
    NSFileHandle *errors = [NSFileHandle fileHandleForWritingAtPath:logFile];
    if (errors != nil) {
        fcntl(errors.fileDescriptor, F_SETFL, O_APPEND);
        self.server.standardError = errors;
    }

    __weak AppDelegate *weakSelf = self;
    self.serverOutput.fileHandleForReading.readabilityHandler = ^(NSFileHandle *handle) {
        NSData *data = handle.availableData;
        if (data.length == 0) {
            handle.readabilityHandler = nil;
            return;
        }
        NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
        dispatch_async(dispatch_get_main_queue(), ^{ [weakSelf serverPrinted:text]; });
    };
    self.server.terminationHandler = ^(NSTask *task) {
        dispatch_async(dispatch_get_main_queue(), ^{ [weakSelf serverEnded]; });
    };

    NSError *error = nil;
    if (![self.server launchAndReturnError:&error]) {
        self.server = nil;
        [self failWith:error.localizedDescription];
    }
}

// Der Server meldet sich einmal mit "READY <Port> <Scanner-IP>".
- (void)serverPrinted:(NSString *)text {
    if (self.ready || text == nil) return;
    [self.received appendString:text];
    for (NSString *line in [self.received componentsSeparatedByString:@"\n"]) {
        NSArray<NSString *> *words = [line componentsSeparatedByString:@" "];
        if (words.count != 3 || ![words[0] isEqualToString:@"READY"]) continue;
        if (![self.received containsString:[line stringByAppendingString:@"\n"]]) return;
        self.ready = YES;
        [self askForLocalNetwork:words[2]];
        NSString *url = [NSString stringWithFormat:@"http://localhost:%@/", words[1]];
        [self.web loadRequest:[NSURLRequest requestWithURL:[NSURL URLWithString:url]]];
        return;
    }
}

// Ein einzelnes leeres Datenpaket an den Scanner (Port 9, wird dort verworfen).
// Dadurch fragt macOS gleich beim ersten Start nach dem Zugriff auf das lokale
// Netzwerk und ordnet die Erlaubnis dieser App zu.
- (void)askForLocalNetwork:(NSString *)address {
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return;
    struct sockaddr_in target = {0};
    target.sin_family = AF_INET;
    target.sin_port = htons(9);
    if (inet_pton(AF_INET, address.UTF8String, &target.sin_addr) == 1) {
        sendto(fd, "", 0, 0, (struct sockaddr *)&target, sizeof target);
    }
    close(fd);
}

- (void)failWith:(NSString *)reason {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = L(@"ScanMyBrother kann nicht weiterarbeiten", @"ScanMyBrother cannot continue");
    alert.informativeText = reason;
    [alert runModal];
    self.quitting = YES;
    [NSApp terminate:nil];
}

#pragma mark Beenden

- (void)serverEnded {
    self.server = nil;
    if (self.quitting) {
        [NSApp replyToApplicationShouldTerminate:YES];
        return;
    }
    NSString *text = L(@"Der Scan-Server wurde unerwartet beendet. Details stehen in %@",
                       @"The scan server stopped unexpectedly. Details are in %@");
    [self failWith:[NSString stringWithFormat:text,
        [self.dataFolder stringByAppendingPathComponent:@"brother_scan_server.log"]]];
}

- (BOOL)windowShouldClose:(NSWindow *)sender {
    [NSApp terminate:nil];
    return NO;
}

- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
    if (self.server == nil) return NSTerminateNow;
    if (self.quitting) return NSTerminateLater;
    if (self.unsavedPages > 0 && ![self confirmLosing:self.unsavedPages]) return NSTerminateCancel;
    [self stopServer];
    return NSTerminateLater;
}

- (BOOL)confirmLosing:(NSInteger)pages {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = L(@"Gesammelte Seiten verwerfen?", @"Discard the collected pages?");
    alert.informativeText = [NSString stringWithFormat:
        L(@"Noch nicht als PDF gesicherte Seiten: %ld", @"Pages not yet saved as a PDF: %ld"), (long)pages];
    [alert addButtonWithTitle:L(@"Zurück", @"Go Back")];
    [alert addButtonWithTitle:L(@"Verwerfen und beenden", @"Discard and Quit")];
    return [alert runModal] == NSAlertSecondButtonReturn;
}

// Der Server bricht einen laufenden Scan erst ordentlich ab. Die App beendet
// sich, sobald er fertig ist (serverEnded).
- (void)stopServer {
    self.quitting = YES;
    if (self.server.isRunning) {
        [self.server terminate];
    }
}

#pragma mark Sichern von PDF und Bild

- (void)userContentController:(WKUserContentController *)controller
      didReceiveScriptMessage:(WKScriptMessage *)message {
    if ([message.name isEqualToString:@"pages"] && [message.body isKindOfClass:NSNumber.class]) {
        self.unsavedPages = [message.body integerValue];
    } else if ([message.name isEqualToString:@"scanner"] && [message.body isKindOfClass:NSString.class]) {
        [self askForLocalNetwork:message.body];
    }
}

- (void)webView:(WKWebView *)webView
    decidePolicyForNavigationResponse:(WKNavigationResponse *)response
                      decisionHandler:(void (^)(WKNavigationResponsePolicy))decide {
    NSString *disposition = @"";
    if ([response.response isKindOfClass:NSHTTPURLResponse.class]) {
        disposition = [(NSHTTPURLResponse *)response.response
            valueForHTTPHeaderField:@"Content-Disposition"] ?: @"";
    }
    decide([disposition hasPrefix:@"attachment"] ? WKNavigationResponsePolicyDownload
                                                 : WKNavigationResponsePolicyAllow);
}

- (void)webView:(WKWebView *)webView
    navigationResponse:(WKNavigationResponse *)response
     didBecomeDownload:(WKDownload *)download {
    download.delegate = self;
}

- (void)download:(WKDownload *)download
    decideDestinationUsingResponse:(NSURLResponse *)response
                 suggestedFilename:(NSString *)name
                 completionHandler:(void (^)(NSURL *))decide {
    // Der Namensvorschlag steht mit Umlauten in der Adresse.
    NSURLComponents *address = [NSURLComponents componentsWithURL:download.originalRequest.URL
                                          resolvingAgainstBaseURL:NO];
    for (NSURLQueryItem *item in address.queryItems) {
        if ([item.name isEqualToString:@"name"] && item.value.length > 0) {
            name = [item.value stringByAppendingPathExtension:@"pdf"];
        }
    }
    NSSavePanel *panel = [NSSavePanel savePanel];
    panel.nameFieldStringValue = name;
    panel.canCreateDirectories = YES;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse answer) {
        self.saveCancelled = answer != NSModalResponseOK;
        if (self.saveCancelled) {
            decide(nil);
            return;
        }
        // Ersetzen wurde im Dialog bestaetigt. WebKit schreibt nur in neue
        // Dateien, die alte Fassung kommt deshalb in den Papierkorb.
        [NSFileManager.defaultManager trashItemAtURL:panel.URL resultingItemURL:nil error:nil];
        decide(panel.URL);
    }];
}

- (void)downloadDidFinish:(WKDownload *)download {
    if ([download.originalRequest.URL.path hasSuffix:@"/pdf"]) self.unsavedPages = 0;
}

- (void)download:(WKDownload *)download
    didFailWithError:(NSError *)error
          resumeData:(NSData *)resumeData {
    if (self.saveCancelled) return;
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = L(@"Die Datei wurde nicht gesichert", @"The file was not saved");
    alert.informativeText = error.localizedDescription;
    [alert beginSheetModalForWindow:self.window completionHandler:nil];
}

#pragma mark Menue

// Die Protokoll-Quellen stehen ausfuehrlicher in README.md.
- (void)showAbout:(id)sender {
    NSMutableParagraphStyle *centered = [[NSMutableParagraphStyle alloc] init];
    centered.alignment = NSTextAlignmentCenter;
    centered.paragraphSpacing = 4;
    NSDictionary *plain = @{
        NSFontAttributeName : [NSFont systemFontOfSize:NSFont.smallSystemFontSize],
        NSForegroundColorAttributeName : NSColor.labelColor,
        NSParagraphStyleAttributeName : centered,
    };
    NSMutableDictionary *bold = [plain mutableCopy];
    bold[NSFontAttributeName] = [NSFont boldSystemFontOfSize:NSFont.smallSystemFontSize];

    NSMutableAttributedString *credits = [[NSMutableAttributedString alloc] init];
    void (^add)(NSString *, NSDictionary *, NSString *) =
        ^(NSString *text, NSDictionary *style, NSString *link) {
        NSMutableDictionary *attributes = [style mutableCopy];
        if (link != nil) attributes[NSLinkAttributeName] = [NSURL URLWithString:link];
        [credits appendAttributedString:
            [[NSAttributedString alloc] initWithString:text attributes:attributes]];
    };

    add(@"Michael Massoth\n", bold, nil);
    add(@"helixrider.de", plain, @"https://helixrider.de");
    add(L(@"\n\nFreie Software unter der GNU GPL, Version 3 oder neuer, ohne jede Gewährleistung.\n\n",
          @"\n\nFree software under the GNU GPL, version 3 or later, with absolutely no warranty.\n\n"),
        plain, nil);
    add(L(@"Basiert auf Erkenntnissen zum Scan-Protokoll aus:\n",
          @"Based on knowledge of the scan protocol from:\n"), bold, nil);
    NSArray<NSArray<NSString *> *> *sources = @[
        @[ @"brscan3", L(@"Linux-Treiber von Brother Industries, Ltd.",
                         @"Linux driver by Brother Industries, Ltd."),
           @"https://github.com/illwieckz/debian_copyist_brother" ],
        @[ @"brother-mfc", L(@"Protokollnotizen von Ruud, Franklin und Dmitri",
                             @"protocol notes by Ruud, Franklin and Dmitri"),
           @"http://brother-mfc.sourceforge.net/network.html" ],
        @[ @"mfc7400c", @"David A. Roberts", @"https://github.com/davidar/mfc7400c" ],
        @[ @"brother2", @"Cody P. Schafer", @"https://github.com/jmesmon/brother2" ],
        @[ @"mfc-7820n", @"Corey Smith, Andrea Maugeri", @"https://github.com/corsmith/mfc-7820n" ],
        @[ @"brscan-mac", @"Ben Sarmiento", @"https://github.com/yowmamasita/brscan-mac" ],
    ];
    for (NSArray<NSString *> *source in sources) {
        add(source[0], plain, source[2]);
        add([NSString stringWithFormat:@" – %@\n", source[1]], plain, nil);
    }
    add(L(@"\nVielen Dank! Aus diesen Projekten wurde kein Programmcode übernommen.\n\n"
          @"Enthält Python (Python Software Foundation License). "
          @"Texterkennung und Namensvorschläge laufen nur auf diesem Mac.\n\n"
          @"Inoffizielles Projekt, nicht mit Brother verbunden. "
          @"Brother ist eine Marke von Brother Industries, Ltd.",
          @"\nThank you! No program code was taken from these projects.\n\n"
          @"Includes Python (Python Software Foundation License). "
          @"Text recognition and name suggestions run on this Mac only.\n\n"
          @"Unofficial project, not affiliated with Brother. "
          @"Brother is a trademark of Brother Industries, Ltd."), plain, nil);

    [NSApp activateIgnoringOtherApps:YES];
    [NSApp orderFrontStandardAboutPanelWithOptions:@{ NSAboutPanelOptionCredits : credits }];
}

- (void)showDataFolder:(id)sender {
    [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:self.dataFolder isDirectory:YES]];
}

- (NSMenu *)addMenu:(NSString *)title to:(NSMenu *)bar {
    NSMenuItem *item = [bar addItemWithTitle:title action:NULL keyEquivalent:@""];
    NSMenu *menu = [[NSMenu alloc] initWithTitle:title];
    item.submenu = menu;
    return menu;
}

- (void)buildMenu {
    NSMenu *bar = [[NSMenu alloc] initWithTitle:@""];

    NSMenu *app = [self addMenu:@"ScanMyBrother" to:bar];
    [app addItemWithTitle:L(@"Über ScanMyBrother", @"About ScanMyBrother")
                   action:@selector(showAbout:) keyEquivalent:@""];
    [app addItem:[NSMenuItem separatorItem]];
    [app addItemWithTitle:L(@"Datenordner mit Log öffnen", @"Open Data Folder with Log")
                   action:@selector(showDataFolder:) keyEquivalent:@""];
    [app addItem:[NSMenuItem separatorItem]];
    [app addItemWithTitle:L(@"ScanMyBrother ausblenden", @"Hide ScanMyBrother")
                   action:@selector(hide:) keyEquivalent:@"h"];
    [app addItemWithTitle:L(@"ScanMyBrother beenden", @"Quit ScanMyBrother")
                   action:@selector(terminate:) keyEquivalent:@"q"];

    NSMenu *edit = [self addMenu:L(@"Bearbeiten", @"Edit") to:bar];
    [edit addItemWithTitle:L(@"Ausschneiden", @"Cut") action:@selector(cut:) keyEquivalent:@"x"];
    [edit addItemWithTitle:L(@"Kopieren", @"Copy") action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:L(@"Einsetzen", @"Paste") action:@selector(paste:) keyEquivalent:@"v"];
    [edit addItemWithTitle:L(@"Alles auswählen", @"Select All")
                    action:@selector(selectAll:) keyEquivalent:@"a"];

    NSMenu *window = [self addMenu:L(@"Fenster", @"Window") to:bar];
    [window addItemWithTitle:L(@"Im Dock ablegen", @"Minimize")
                      action:@selector(performMiniaturize:) keyEquivalent:@"m"];
    [window addItemWithTitle:L(@"Schließen", @"Close")
                      action:@selector(performClose:) keyEquivalent:@"w"];

    NSApp.mainMenu = bar;
    NSApp.windowsMenu = window;
}

@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        AppDelegate *delegate = [[AppDelegate alloc] init];
        app.delegate = delegate;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app run];
    }
    return 0;
}
