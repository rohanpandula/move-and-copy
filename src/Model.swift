import AVFoundation
import AppKit
import SwiftUI
import UserNotifications

typealias J = [String: Any]
extension Dictionary where Key == String, Value == Any {
    func str(_ k: String) -> String { self[k] as? String ?? "" }
    func flag(_ k: String) -> Bool { self[k] as? Bool ?? false }
    func num(_ k: String) -> Double { (self[k] as? NSNumber)?.doubleValue ?? 0 }
    var files: [J] { self["files"] as? [J] ?? [] }
}
func amount(_ n: Double) -> String {
    ByteCountFormatter.string(fromByteCount: Int64(n), countStyle: .decimal)
}
enum Screen { case idle, scan, choose, transfer, done, error }
final class Agent: ObservableObject {
    @Published var screen: Screen = .idle
    @Published var online: String = ""
    @Published private(set) var prefs = Preferences.load()
    private var generation = UUID()
    var configured: Bool { prefs.problem == nil }
    var connectionStatus: String {
        if !online.isEmpty { return online }
        return configured
            ? "\(prefs.libraryName) on \(prefs.serverName)" : "Set up your server in Settings"
    }
    var onSettings: () -> Void = {}
    var settingsPage: SettingsPage?
    func open(_ page: SettingsPage) {
        settingsPage = page
        onSettings()
    }
    static var workerURL: URL {
        Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/MediaWorker")
    }
    static var dependencies: Bool {
        let fm = FileManager.default
        return fm.isExecutableFile(atPath: workerURL.path)
            && fm.isExecutableFile(atPath: "/usr/bin/perl")
            && fm.isReadableFile(
                atPath: Bundle.main.resourceURL!.appendingPathComponent("ExifTool/exiftool").path)
    }
    func discover() {
        for url in FileManager.default.mountedVolumeURLs(
            includingResourceValuesForKeys: nil, options: []) ?? []
        {
            detect(url, auto: prefs.scanAtLaunch)
        }
    }

    func closeSettings(_ updated: Preferences?) {
        guard settings, !busy else { return }
        settings = false
        if let next = updated {
            let old = prefs
            next.save()
            prefs = next
            if old.prepare != next.prepare { prepare = next.prepare }
            if old.route != next.route || old.cameraOnly != next.cameraOnly
                || old.excluded != next.excluded
            {
                generation = UUID()
                testing = false
                online = ""
                devices.removeAll()
                reviews.removeAll()
                lastSelection.removeAll()
                pending.removeAll()
                probes.removeAll()
                doc = [:]
                volume = [:]
                screen = .idle
                discover()
            } else if old.media != next.media && screen == .choose {
                selectAvailable(next.media)
            }
            if !next.scanOnConnect { pending.removeAll() }
        }
        if screen == .idle && !pending.isEmpty { reset() } else { onShow() }
    }

    static func request(_ args: [String], prefs: Preferences) -> J? {
        let p = worker(args, prefs: prefs)
        let out = Pipe()
        p.standardOutput = out
        guard (try? p.run()) != nil else { return nil }
        let bytes = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return try? JSONSerialization.jsonObject(with: bytes) as? J
    }

    private var testing = false
    func health() {
        guard Self.dependencies else {
            online = "Media helper unavailable"
            return
        }
        guard configured else {
            online = "Set up your server in Settings"
            return
        }
        guard !testing else { return }
        let requested = generation
        testing = true
        online = "Checking \(prefs.serverName)…"
        DispatchQueue.global(qos: .utility).async { [prefs] in
            let success = Agent.request(["health"], prefs: prefs)?.flag("reachable") == true
            let msg =
                success
                ? "\(prefs.libraryName) on \(prefs.serverName) is reachable"
                : "Can’t reach \(prefs.serverName). Check Local Network access and SSH in Settings."
            DispatchQueue.main.async {
                guard requested == self.generation else { return }
                self.online = msg
                self.testing = false
                NSLog("Move & Copy connectivity check: %@", msg)
            }
        }
    }
    var settings = false
    @Published var selected: Mode = .both
    @Published var status: J = [:]
    @Published var receipt = ""
    @Published var progress = [Double]()
    @Published var result: J = [:]
    @Published var pauseRequested = false
    func togglePause() {
        guard let p = process, p.isRunning, screen == .transfer,
            ["Copying", "Paused"].contains(status.str("phase"))
        else { return }
        if kill(p.processIdentifier, pauseRequested ? SIGUSR2 : SIGUSR1) == 0 {
            pauseRequested.toggle()
        }
    }
    @Published var prepare = true
    @Published var ejecting = false
    @Published var ejected = false
    @Published var ejectError = ""
    @Published var preview: J = [:]
    @Published var backup: J = [:]
    @Published var thumbnails: [NSImage?] = []
    var linked: Bool { LibraryLink.matches(prefs) }
    var preparing: Bool {
        linked && prepare && selected.photosOn && !pics.isEmpty && LibraryLink.active
    }
    var awaiting = false
    var shouldEject = false
    var ready: Bool { preview.num("total") > 0 && preview.num("ready") == preview.num("total") }
    var canEject: Bool {
        volume.flag("card") && devices[volume.str("path")] != nil && !sourceDisconnected && !ejected
            && !ejecting
    }
    var wholeCard: Bool { chosen.count == groups.count && (doc["held"] as? [String] ?? []).isEmpty }
    var copyCount: Int { chosen.filter { $0.files.contains { !$0.flag("exists") } }.count }
    var newBytes: Double {
        chosen.flatMap { $0.files }.filter { !$0.flag("exists") }.reduce(0) {
            $0 + (($1["sig"] as? [NSNumber])?[2].doubleValue ?? 0)
        }
    }
    var thumbnailGeneration = UUID()
    func loadFilm() {
        let id = UUID()
        thumbnailGeneration = id
        thumbnails = []
        let root = URL(fileURLWithPath: volume.str("path"))
        let paths = groups.prefix(5).map {
            ($0.files.first?.str("rel") ?? "", $0.str("kind") == "video")
        }
        DispatchQueue.global(qos: .utility).async {
            let images = paths.map { item -> NSImage? in
                let (rel, video) = item
                let url = root.appendingPathComponent(rel)
                guard url.resolvingSymlinksInPath() == url else { return nil }
                if video {
                    let gen = AVAssetImageGenerator(asset: AVURLAsset(url: url))
                    gen.appliesPreferredTrackTransform = true
                    gen.maximumSize = CGSize(width: 220, height: 220)
                    if let image = try? gen.copyCGImage(at: .zero, actualTime: nil) {
                        return NSImage(cgImage: image, size: .zero)
                    }
                    return nil
                }
                guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
                    let image = CGImageSourceCreateThumbnailAtIndex(
                        source, 0,
                        [
                            kCGImageSourceCreateThumbnailFromImageIfAbsent: true,
                            kCGImageSourceThumbnailMaxPixelSize: 220,
                            kCGImageSourceCreateThumbnailWithTransform: true,
                        ] as CFDictionary)
                else { return nil }
                return NSImage(cgImage: image, size: .zero)
            }
            DispatchQueue.main.async { if self.thumbnailGeneration == id { self.thumbnails = images } }
        }
    }
    func eject() {
        guard screen == .done && canEject else { return }
        ejecting = true
        ejectError = ""
        run(["eject"], volume)
    }
    func endEject(_ ok: Bool) {
        release()
        ejecting = false
        ejected = ok
        if !ok { ejectError = "Couldn’t confirm ejection. Eject in Finder before disconnecting." }
    }
    func followUp() {
        guard linked, !receipt.isEmpty else { return }
        NotificationCenter.default.post(name: LibraryLink.arrival, object: nil)
        let name = (receipt as NSString).lastPathComponent
        let job = receipt
        DispatchQueue.global(qos: .utility).async {
            let info = LibraryLink.call("backup", name)
            DispatchQueue.main.async {
                if self.receipt == job { self.backup = info }
            }
        }
        if awaiting { monitor(job, title, Date().addingTimeInterval(21600), prefs.notifyReady) }
    }
    func monitor(_ job: String, _ camera: String, _ until: Date, _ notify: Bool) {
        DispatchQueue.global(qos: .utility).async {
            let info = LibraryLink.call("status", (job as NSString).lastPathComponent)
            DispatchQueue.main.async {
                let current = self.receipt == job
                if current { self.preview = info }
                if info.num("total") > 0 && info.num("total") == info.num("ready") {
                    if notify { LibraryLink.notify(camera) }
                } else if info.num("blocked") > 0 {
                    return
                } else if Date() < until && (current || notify) {
                    DispatchQueue.main.asyncAfter(deadline: .now() + (current ? 10 : 60)) {
                        self.monitor(job, camera, until, notify)
                    }
                } else if current {
                    self.preview = ["error": "Timed out"]
                }
            }
        }
    }
    @Published var detail = ""
    @Published var volume: J = [:]
    @Published var doc: J = [:]
    @Published var moving = false
    @Published var committing = false
    @Published var pending = [J]()
    @Published var devices = [String: J]()
    // Valid only for this mount. Never persist a selection across reconnects.
    @Published private(set) var reviews = [String: J]()
    private var lastSelection = [String: Mode]()
    private var sourceDisconnected = false
    var onShow: () -> Void = {}
    var onHide: () -> Void = {}
    var process: Process?
    var input: Pipe?
    var serial = UUID()
    var active: NSObjectProtocol?
    var groups: [J] { doc["groups"] as? [J] ?? [] }
    var pics: [J] { groups.filter { $0.str("kind") == "photo" } }
    var movies: [J] { groups.filter { $0.str("kind") == "video" } }
    var chosen: [J] { groups.filter { selected == .both || $0.str("kind") == selected.key } }
    var allBytes: Double {
        groups.flatMap { $0.files }.reduce(0) { $0 + (($1["sig"] as? [NSNumber])?[2].doubleValue ?? 0) }
    }
    var busy: Bool { screen == .scan || screen == .transfer || ejecting }
    var available: Bool {
        !chosen.isEmpty && !(selected.photosOn && !pics.isEmpty && !doc.str("photoError").isEmpty)
            && !(selected.videosOn && !movies.isEmpty && !doc.str("videoError").isEmpty)
    }
    var title: String {
        let model = doc.str("model")
        if model == "NIKON Z f" { return "Nikon Zf" }
        if model == "ILCE-7RM6" { return "Sony α7R VI" }
        return model.isEmpty ? volume.str("name") : model
    }
    static func worker(_ args: [String], prefs: Preferences) -> Process {
        let p = Process()
        p.executableURL = workerURL
        p.environment = ProcessInfo.processInfo.environment.merging(prefs.environment) { _, new in new }
        p.environment?["MC_PREPARE"] = nil
        p.arguments = args
        p.standardError = FileHandle.standardError
        return p
    }
    var probes = [String: UUID]()
    func detect(_ u: URL, auto: Bool) {
        guard configured && Self.dependencies else { return }
        let path = u.path
        guard u.deletingLastPathComponent().path == "/Volumes", !u.lastPathComponent.hasPrefix("."),
            devices[path] == nil
        else { return }
        let token = UUID()
        probes[path] = token
        DispatchQueue.global(qos: .utility).async { [prefs] in
            defer {
                DispatchQueue.main.async { if self.probes[path] == token { self.probes[path] = nil } }
            }
            guard let info = try? u.resourceValues(forKeys: [.volumeIsLocalKey]),
                info.volumeIsLocal == true
            else { return }
            guard let v = Agent.request(["probe", path], prefs: prefs)?["vol"] as? J else { return }
            DispatchQueue.main.async {
                guard self.probes[path] == token && self.devices[path] == nil else { return }
                self.devices[path] = v
                if auto {
                    if self.screen == .idle && !self.settings {
                        self.scan(v)
                    } else {
                        self.pending.append(v)
                        if !self.settings { self.onShow() }
                    }
                }
            }
        }
    }
    func unmount(_ path: String) {
        reviews[path] = nil
        lastSelection[path] = nil
        probes[path] = nil
        devices[path] = nil
        pending.removeAll { $0.str("path") == path }
        if volume.str("path") == path { sourceDisconnected = true }
        if volume.str("path") == path && screen != .done {
            if !committing { cancel() }
            if !committing {
                detail = "Device disconnected. No originals were removed."
                screen = .error
            }
        }
    }
    func cancel() {
        guard !committing else { return }
        serial = UUID()
        if let p = process, p.isRunning { p.terminate() }
        release()
    }
    func release() {
        if let token = active {
            ProcessInfo.processInfo.endActivity(token)
            active = nil
        }
        try? input?.fileHandleForWriting.close()
        input = nil
        process = nil
    }
    func reset() {
        guard !committing && !ejecting else { return }
        cancel()
        screen = .idle
        doc = [:]
        volume = [:]
        settings = false
        detail = ""
        receipt = ""
        status = [:]
        thumbnailGeneration = UUID()
        thumbnails = []
        if !pending.isEmpty {
            let v = pending.removeFirst()
            scan(v)
        } else {
            onHide()
        }
    }
    func scan(_ v: J) {
        guard !settings && !busy && !committing && devices[v.str("path")] != nil else { return }
        reviews[v.str("path")] = nil
        lastSelection[v.str("path")] = nil
        settings = false
        doc = [:]
        volume = v
        sourceDisconnected = false
        ejected = false
        receipt = ""
        prepare = prefs.prepare
        selected = prefs.media
        screen = .scan
        pending.removeAll { $0.str("path") == v.str("path") }
        status = ["phase": "Looking for photos and videos"]
        onShow()
        run(["scan"], v)
    }
    func selectAvailable(_ choice: Mode) {
        if pics.isEmpty && !movies.isEmpty {
            selected = .videos
        } else if movies.isEmpty && !pics.isEmpty {
            selected = .photos
        } else {
            selected = choice
        }
    }
    func review(_ v: J, choice: Mode? = nil) {
        let path = v.str("path")
        guard !settings && !busy && !committing, let device = devices[path] else { return }
        guard let saved = reviews[path] else {
            scan(device)
            return
        }
        volume = device
        sourceDisconnected = false
        ejected = false
        prepare = prefs.prepare
        doc = saved
        loadFilm()
        selectAvailable(choice ?? lastSelection[path] ?? prefs.media)
        receipt = ""
        detail = ""
        settings = false
        screen = .choose
        NSLog("Reopened review with %d photos and %d videos", pics.count, movies.count)
        onShow()
    }
    func retryChecks() {
        guard screen == .choose, !doc.str("videoError").isEmpty || !doc.str("photoError").isEmpty else {
            return
        }
        screen = .scan
        status = ["phase": "Checking matches on \(prefs.serverName)"]
        run(["check-videos"], doc)
    }
    var otherMedia: Mode? {
        if selected == .videos && !pics.isEmpty { return .photos }
        if selected == .photos && !movies.isEmpty { return .videos }
        return nil
    }
    func begin(_ move: Bool) {
        guard
            screen == .choose && available && !settings
                && (!move || (!prefs.copyOnly && volume.flag("writable")))
        else { return }
        reviews[volume.str("path")] = nil
        moving = move
        awaiting = preparing
        shouldEject = prefs.ejectCamera && wholeCard && canEject
        ejected = false
        ejectError = ""
        preview = [:]
        backup = [:]
        result = [:]
        if awaiting && prefs.notifyReady && Bundle.main.bundleIdentifier == "com.rohanpandula.MoveCopy" {
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { _, _ in }
        }
        screen = .transfer
        status = ["phase": "Checking \(prefs.serverName)"]
        progress = []
        pauseRequested = false
        receipt = ""
        detail = ""
        run([move ? "move" : "copy", selected.key], doc)
    }
    func fail(_ msg: String) {
        if ejecting {
            endEject(false)
            return
        }
        let partial = committing
        release()
        committing = false
        detail =
            msg
            + (partial
                ? "\nCleanup was interrupted. Check the receipt before retrying."
                : "\nNo originals were removed.")
        screen = .error
        onShow()
    }
    func receive(_ row: J) {
        switch row.str("event") {
        case "ejected": endEject(true)
        case "progress":
            if row.str("phase") == "Paused" {
                pauseRequested = true
            } else if row.str("phase") != "Copying" {
                pauseRequested = false
            }
            if row.str("phase") == "Copying", row.num("speed") > 0 {
                progress = Array((progress + [row.num("speed")]).suffix(65))
            }
            status = row
        case "receipt": receipt = row.str("receipt")
        case "scan":
            doc = row["doc"] as? J ?? [:]
            selectAvailable(selected)
            loadFilm()
            reviews[volume.str("path")] = doc
            lastSelection[volume.str("path")] = selected
            NSLog("Review ready with %d photos and %d videos", pics.count, movies.count)
            screen = .choose
            release()
            onShow()
        case "commit":
            guard moving, screen == .transfer, devices[volume.str("path")] != nil, let pipe = input else {
                cancel()
                fail("Connection changed.")
                return
            }
            committing = true
            do { try pipe.fileHandleForWriting.write(contentsOf: Data("commit\n".utf8)) } catch {
                fail("Cleanup did not finish.")
            }
        case "done":
            result = row
            result["doc"] = nil
            let path = volume.str("path")
            if let updated = row["doc"] as? J, !sourceDisconnected, devices[path] != nil {
                doc = updated
                reviews[path] = updated
                lastSelection[path] = otherMedia ?? selected
            }
            release()
            committing = false
            screen = .done
            followUp()
            if shouldEject { eject() }
            if prefs.sound { NSSound(named: "Glass")?.play() }
            if prefs.showReceipt && !receipt.isEmpty {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: receipt)])
            }
            onShow()
        case "error": fail(row.str("message"))
        default: break
        }
    }
    func run(_ args: [String], _ data: J) {
        let id = UUID()
        serial = id
        let p = Self.worker(args, prefs: prefs)
        if ["move", "copy"].contains(args.first ?? ""), linked, selected.photosOn, !pics.isEmpty,
            LibraryLink.active
        {
            p.environment?["MC_PREPARE"] = prepare ? "1" : "0"
        }
        let out = Pipe()
        let writer = Pipe()
        process = p
        input = writer
        p.standardOutput = out
        p.standardInput = writer
        active = ProcessInfo.processInfo.beginActivity(
            options: [.userInitiated, .idleSystemSleepDisabled], reason: "Checking camera storage")
        do {
            let payload = try JSONSerialization.data(withJSONObject: data) + Data([10])
            try p.run()
            DispatchQueue.global(qos: .userInitiated).async {
                do { try writer.fileHandleForWriting.write(contentsOf: payload) } catch {
                    if p.isRunning { p.terminate() }
                }
                var buffer = Data()
                let handle = out.fileHandleForReading
                while true {
                    let chunk = handle.availableData
                    if chunk.isEmpty { break }
                    buffer.append(chunk)
                    while let end = buffer.firstIndex(of: 10) {
                        let line = buffer[..<end]
                        if let row = try? JSONSerialization.jsonObject(with: line) as? J {
                            DispatchQueue.main.async { if self.serial == id { self.receive(row) } }
                        }
                        buffer.removeSubrange(...end)
                    }
                }
                p.waitUntilExit()
                DispatchQueue.main.async {
                    if self.serial == id && self.busy {
                        self.fail("The transfer helper stopped. Check disk access and your connection.")
                    }
                }
            }
        } catch { fail(error.localizedDescription) }
    }
}
