import AVFoundation
import AppKit
import DiskArbitration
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
func formatDuration(_ seconds: Double) -> String {
    let s = max(1, Int(round(seconds)))
    if s < 60 { return "\(s)s" }
    let m = s / 60
    let rem = s % 60
    if m < 60 { return rem == 0 ? "\(m)m" : "\(m)m \(rem)s" }
    let h = m / 60
    let rm = m % 60
    return rm == 0 ? "\(h)h" : "\(h)h \(rm)m"
}
func prettyCamera(_ model: String) -> String {
    let map: [String: String] = [
        "NIKON Z f": "Nikon Zf",
        "NIKON Z 8": "Nikon Z8",
        "NIKON Z 9": "Nikon Z9",
        "NIKON Z 6_3": "Nikon Z6 III",
        "NIKON Z 7_2": "Nikon Z7 II",
        "NIKON Z 6_2": "Nikon Z6 II",
        "ILCE-7CR": "Sony α7CR",
        "ILCE-7RM6": "Sony α7R VI",
        "ILCE-7RM5": "Sony α7R V",
        "ILCE-7RM4": "Sony α7R IV",
        "ILCE-7M4": "Sony α7 IV",
        "ILCE-7CM2": "Sony α7C II",
        "ILCE-1": "Sony α1",
        "ILCE-1M2": "Sony α1 II",
        "ILCE-9M3": "Sony α9 III",
        "ILME-FX3": "Sony FX3",
        "ILME-FX30": "Sony FX30",
        "ZV-E1": "Sony ZV-E1",
        "Canon EOS R5m2": "Canon EOS R5 II",
    ]
    return map[model] ?? model
}
enum Screen { case idle, scan, choose, transfer, done, error }
final class Agent: ObservableObject {
    @Published var screen: Screen = .idle { didSet { onMenuUpdate() } }
    @Published var online: String = ""
    @Published var serverFreeBytes: Double = 0
    @Published var serverTotalBytes: Double = 0
    @Published private(set) var prefs = Preferences.load()
    private var generation = UUID()
    init() { refreshLinkState() }
    var configured: Bool { prefs.problem == nil }
    var connectionStatus: String {
        let base: String
        if !online.isEmpty {
            base = online
        } else {
            base = configured
                ? "\(prefs.libraryName) on \(prefs.serverName)" : "Set up your server in Settings"
        }
        if configured && serverFreeBytes > 0 && !base.contains("free") && !base.contains("Can’t reach")
            && !base.contains("Checking")
        {
            return base + " · \(amount(serverFreeBytes)) free"
        }
        return base
    }
    var lowServerSpace: Bool {
        serverFreeBytes > 0 && (newBytes + 10_000_000_000) > serverFreeBytes
    }
    var outOfServerSpace: Bool {
        serverFreeBytes > 0 && newBytes > serverFreeBytes
    }
    var hasFutureDate: Bool {
        let fmt = DateFormatter()
        fmt.calendar = Calendar(identifier: .gregorian)
        fmt.dateFormat = "yyyy-MM-dd"
        guard let tomorrow = Calendar.current.date(byAdding: .day, value: 1, to: Date()) else { return false }
        let cutoff = fmt.string(from: tomorrow)
        return groups.contains { $0.str("day") > cutoff }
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
                serverFreeBytes = 0
                serverTotalBytes = 0
                devices.removeAll()
                capacities.removeAll()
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
            refreshLinkState()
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
            let res = Agent.request(["health"], prefs: prefs)
            let success = res?.flag("reachable") == true
            let free = res?.num("free") ?? 0
            let total = res?.num("total") ?? 0
            let msg =
                success
                ? "\(prefs.libraryName) on \(prefs.serverName) is reachable"
                : "Can’t reach \(prefs.serverName). Check Local Network access and SSH in Settings."
            DispatchQueue.main.async {
                guard requested == self.generation else { return }
                self.online = msg
                self.serverFreeBytes = success ? free : 0
                self.serverTotalBytes = success ? total : 0
                self.testing = false
                NSLog("Move & Copy connectivity check: %@", msg)
            }
        }
    }
    var settings = false
    @Published var selected: Mode = .both
    @Published var status: J = [:] { didSet { onMenuUpdate() } }
    @Published var receipt = ""
    @Published var progress = [Double]()
    @Published var result: J = [:]
    @Published var pauseRequested = false { didSet { onMenuUpdate() } }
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
    @Published var lightroomActive = false
    @Published var lightroomMode = ""
    @Published var previewWidth = 2560
    static let lightroomIcon: NSImage? = LibraryLink.appURL.map {
        NSWorkspace.shared.icon(forFile: $0.path)
    }
    var onLayout: () -> Void = {}
    var onMenuUpdate: () -> Void = {}
    func refreshLinkState() {
        DispatchQueue.global(qos: .utility).async {
            let mode = LibraryLink.mode
            let active = ["auto", "manual"].contains(mode)
            let width = PresetOptions.load().width
            DispatchQueue.main.async {
                if self.lightroomMode != mode { self.lightroomMode = mode }
                if self.lightroomActive != active { self.lightroomActive = active }
                if self.previewWidth != width { self.previewWidth = width }
            }
        }
    }
    var linked: Bool { LibraryLink.matches(prefs) }
    var preparing: Bool {
        linked && prepare && selected.photosOn && !pics.isEmpty && lightroomActive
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
            var images = [NSImage?](repeating: nil, count: paths.count)
            let lock = NSLock()
            DispatchQueue.concurrentPerform(iterations: paths.count) { idx in
                let (rel, video) = paths[idx]
                let url = root.appendingPathComponent(rel)
                guard url.resolvingSymlinksInPath() == url else { return }
                var thumb: NSImage?
                if video {
                    let gen = AVAssetImageGenerator(asset: AVURLAsset(url: url))
                    gen.appliesPreferredTrackTransform = true
                    gen.maximumSize = CGSize(width: 220, height: 220)
                    if let image = try? gen.copyCGImage(at: .zero, actualTime: nil) {
                        thumb = NSImage(cgImage: image, size: .zero)
                    }
                } else if let source = CGImageSourceCreateWithURL(url as CFURL, nil),
                    let image = CGImageSourceCreateThumbnailAtIndex(
                        source, 0,
                        [
                            kCGImageSourceCreateThumbnailFromImageIfAbsent: true,
                            kCGImageSourceThumbnailMaxPixelSize: 220,
                            kCGImageSourceCreateThumbnailWithTransform: true,
                        ] as CFDictionary)
                {
                    thumb = NSImage(cgImage: image, size: .zero)
                }
                if let thumb {
                    lock.lock()
                    images[idx] = thumb
                    lock.unlock()
                }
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
    func ejectDevice(_ v: J) {
        guard !busy && !committing && v.flag("card") else { return }
        let path = v.str("path")
        guard devices[path] != nil else { return }
        DispatchQueue.global(qos: .utility).async { [prefs] in
            let p = Self.worker(["eject"], prefs: prefs)
            let writer = Pipe()
            let out = Pipe()
            p.standardInput = writer
            p.standardOutput = out
            if let data = try? JSONSerialization.data(withJSONObject: v) + Data([10]),
                (try? p.run()) != nil
            {
                try? writer.fileHandleForWriting.write(contentsOf: data)
                try? writer.fileHandleForWriting.close()
                _ = out.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
            }
        }
    }
    func openDestinationFolder(_ relFolder: String) -> Bool {
        let fm = FileManager.default
        if linked {
            let sortedRoot = LibraryLink.profile.str("sortedPath")
            if !sortedRoot.isEmpty, relFolder.hasPrefix(prefs.sorted + "/") {
                let tail = String(relFolder.dropFirst(prefs.sorted.count + 1))
                let url = URL(fileURLWithPath: sortedRoot).appendingPathComponent(tail)
                if fm.fileExists(atPath: url.path) {
                    return NSWorkspace.shared.open(url)
                }
            }
        }
        let mounted = URL(fileURLWithPath: "/Volumes/\(prefs.libraryName)").appendingPathComponent(relFolder)
        if fm.fileExists(atPath: mounted.path) {
            return NSWorkspace.shared.open(mounted)
        }
        return false
    }
    func destinationFolderURL(_ relFolder: String) -> URL? {
        let fm = FileManager.default
        if linked {
            let sortedRoot = LibraryLink.profile.str("sortedPath")
            if !sortedRoot.isEmpty, relFolder.hasPrefix(prefs.sorted + "/") {
                let tail = String(relFolder.dropFirst(prefs.sorted.count + 1))
                let url = URL(fileURLWithPath: sortedRoot).appendingPathComponent(tail)
                if fm.fileExists(atPath: url.path) { return url }
            }
        }
        let mounted = URL(fileURLWithPath: "/Volumes/\(prefs.libraryName)").appendingPathComponent(relFolder)
        return fm.fileExists(atPath: mounted.path) ? mounted : nil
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
            let mode = LibraryLink.mode
            let active = ["auto", "manual"].contains(mode)
            DispatchQueue.main.async {
                if self.lightroomMode != mode { self.lightroomMode = mode }
                if self.lightroomActive != active { self.lightroomActive = active }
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
    @Published var pending = [J]() { didSet { onMenuUpdate() } }
    @Published var devices = [String: J]() { didSet { onMenuUpdate() } }
    @Published var capacities = [String: String]()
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
        return model.isEmpty ? volume.str("name") : prettyCamera(model)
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
    static func isExternalCandidate(_ url: URL) -> Bool {
        guard let session = DASessionCreate(kCFAllocatorDefault),
            let disk = DADiskCreateFromVolumePath(kCFAllocatorDefault, session, url as CFURL),
            let desc = DADiskCopyDescription(disk) as? [String: Any]
        else { return true }
        if (desc[kDADiskDescriptionDeviceInternalKey as String] as? Bool) == true { return false }
        let proto = (desc[kDADiskDescriptionDeviceProtocolKey as String] as? String) ?? ""
        if ["Disk Image", "Virtual Interface", "Network"].contains(proto) { return false }
        if ((desc[kDADiskDescriptionVolumeNameKey as String] as? String) ?? "").uppercased() == "PMHOME" {
            return false
        }
        return true
    }
    static func volumeCapacityText(_ url: URL) -> String {
        guard
            let vals = try? url.resourceValues(forKeys: [
                .volumeTotalCapacityKey, .volumeAvailableCapacityKey,
            ]),
            let total = vals.volumeTotalCapacity, total > 0
        else { return "" }
        if let avail = vals.volumeAvailableCapacity {
            let used = max(0, total - avail)
            return "\(amount(Double(used))) used of \(amount(Double(total)))"
        }
        return amount(Double(total))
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
                info.volumeIsLocal == true,
                Self.isExternalCandidate(u)
            else { return }
            guard let v = Agent.request(["probe", path], prefs: prefs)?["vol"] as? J else { return }
            let cap = Self.volumeCapacityText(u)
            DispatchQueue.main.async {
                guard self.probes[path] == token && self.devices[path] == nil else { return }
                self.devices[path] = v
                if !cap.isEmpty { self.capacities[path] = cap }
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
        capacities[path] = nil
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
        refreshLinkState()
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
        refreshLinkState()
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
        let liveActive = LibraryLink.active
        lightroomActive = liveActive
        lightroomMode = LibraryLink.mode
        moving = move
        awaiting = linked && prepare && selected.photosOn && !pics.isEmpty && liveActive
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
            if let sp = doc["serverSpace"] as? J {
                let free = sp.num("free")
                let total = sp.num("total")
                if free > 0 { serverFreeBytes = free }
                if total > 0 { serverTotalBytes = total }
            }
            selectAvailable(selected)
            loadFilm()
            reviews[volume.str("path")] = doc
            lastSelection[volume.str("path")] = selected
            NSLog("Review ready with %d photos and %d videos", pics.count, movies.count)
            screen = .choose
            release()
            refreshLinkState()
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
            refreshLinkState()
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
