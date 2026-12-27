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
    func int(_ k: String) -> Int {
        if let i = self[k] as? Int { return i }
        if let n = self[k] as? NSNumber {
            let d = n.doubleValue
            guard d.isFinite, d >= -9_007_199_254_740_992, d <= 9_007_199_254_740_992 else { return 0 }
            return Int(d)
        }
        return 0
    }
    var files: [J] { self["files"] as? [J] ?? [] }
}
func amount(_ n: Double) -> String {
    guard n.isFinite, n >= 0, n < Double(Int64.max / 2) else { return "0 bytes" }
    return ByteCountFormatter.string(fromByteCount: Int64(n), countStyle: .decimal)
}
func formatDuration(_ seconds: Double) -> String {
    guard seconds.isFinite, seconds >= 0, seconds < 365 * 86400 else { return "—" }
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
        "ILCE-7M5": "Sony α7 V",
        "ILCE-7CM2": "Sony α7C II",
        "ILCE-6700": "Sony α6700",
        "ILCE-1": "Sony α1",
        "ILCE-1M2": "Sony α1 II",
        "ILCE-9M3": "Sony α9 III",
        "ILME-FX3": "Sony FX3",
        "ILME-FX30": "Sony FX30",
        "ZV-E1": "Sony ZV-E1",
        "ZV-E10M2": "Sony ZV-E10 II",
        "Canon EOS R5m2": "Canon EOS R5 II",
        "RICOH GR III": "Ricoh GR III",
        "RICOH GR IIIx": "Ricoh GR IIIx",
        "RICOH GR IV": "Ricoh GR IV",
        "X100VI": "Fujifilm X100VI",
        "X100V": "Fujifilm X100V",
        "X-T5": "Fujifilm X-T5",
        "X-H2": "Fujifilm X-H2",
        "X-H2S": "Fujifilm X-H2S",
        "GFX100 II": "Fujifilm GFX100 II",
        "GFX100S II": "Fujifilm GFX100S II",
        "LEICA Q3": "Leica Q3",
        "LEICA Q3 43": "Leica Q3 43",
        "LEICA M11": "Leica M11",
    ]
    return map[model] ?? model
}
enum Screen { case idle, scan, choose, transfer, done, error }
final class Agent: ObservableObject {
    @Published var screen: Screen = .idle { didSet { onMenuUpdate() } }
    @Published var online: String = ""
    @Published var serverFreeBytes: Double = 0
    @Published var hasServerSpace: Bool = false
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
        if configured && (hasServerSpace || serverFreeBytes > 0) && !base.contains("free") && !base.contains("Can’t reach")
            && !base.contains("Checking")
        {
            return base + " · \(amount(serverFreeBytes)) free"
        }
        return base
    }
    var lowServerSpace: Bool {
        (hasServerSpace || serverFreeBytes > 0) && (newBytes + 10_000_000_000) > serverFreeBytes
    }
    var outOfServerSpace: Bool {
        (hasServerSpace || serverFreeBytes > 0) && newBytes > serverFreeBytes
    }
    var hasFutureDate: Bool {
        let fmt = DateFormatter()
        fmt.calendar = Calendar(identifier: .gregorian)
        fmt.dateFormat = "yyyy-MM-dd"
        guard let tomorrow = Calendar.current.date(byAdding: .day, value: 1, to: Date()) else { return false }
        let cutoff = fmt.string(from: tomorrow)
        return chosen.contains { $0.str("day") > cutoff }
    }
    var onSettings: () -> Void = {}
    var onHistory: (HistoryTab) -> Void = { _ in }
    var settingsPage: SettingsPage?
    func open(_ page: SettingsPage) {
        settingsPage = page
        onSettings()
    }
    func openHistory(_ tab: HistoryTab = .history) {
        onHistory(tab)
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
            detect(url, auto: prefs.scanAtLaunch, fromLaunch: true)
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
                hasServerSpace = false
                devices.removeAll()
                capacities.removeAll()
                rawVolumes.removeAll()
                rawStats.removeAll()
                for timer in cameraSettleTimers.values { timer.cancel() }
                cameraSettleTimers.removeAll()
                cameraSettleFromLaunch.removeAll()
                reviews.removeAll()
                lastSelection.removeAll()
                pending.removeAll()
                probes.removeAll()
                doc = [:]
                volume = [:]
                reviewing = false
                screen = .idle
                discover()
            } else if old.media != next.media && screen == .choose {
                selectAvailable(next.media)
            }
            if !next.scanOnConnect {
                pending.removeAll()
                for (k, timer) in cameraSettleTimers where cameraSettleFromLaunch[k] != true {
                    timer.cancel()
                    cameraSettleTimers.removeValue(forKey: k)
                    cameraSettleFromLaunch.removeValue(forKey: k)
                }
            }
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
            let msg =
                success
                ? "\(prefs.libraryName) on \(prefs.serverName) is reachable"
                : "Can’t reach \(prefs.serverName). Allow Local Network in System Settings, then check Destination in Move & Copy."
            DispatchQueue.main.async {
                guard requested == self.generation else { return }
                self.online = msg
                self.serverFreeBytes = success ? free : 0
                self.hasServerSpace = success && res?["free"] != nil
                self.testing = false
                NSLog("Move & Copy connectivity check: %@", msg)
            }
        }
    }
    var settings = false
    @Published var reviewing = false
    @Published var stoppedByUser = false
    @Published var completedHeld = [String]()
    @Published var selected: Mode = .both {
        didSet {
            if screen == .choose {
                let k = key(for: volume)
                if !k.isEmpty { lastSelection[k] = selected }
            }
        }
    }
    @Published var status: J = [:] { didSet { onMenuUpdate() } }
    @Published var receipt = ""
    @Published var progress = [Double]()
    @Published var result: J = [:]
    @Published var pauseRequested = false { didSet { onMenuUpdate() } }
    private var ignoringStalePause = false
    @Published var confirmMovePrompt = false
    @Published var idleNotice = ""
    @Published var ejectingDevices = Set<String>() { didSet { onMenuUpdate() } }
    func togglePause() {
        guard let p = process, p.isRunning, screen == .transfer,
            ["Copying", "Paused"].contains(status.str("phase"))
        else { return }
        if kill(p.processIdentifier, pauseRequested ? SIGUSR2 : SIGUSR1) == 0 {
            pauseRequested.toggle()
            ignoringStalePause = !pauseRequested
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
    var awaiting = false
    var shouldEject = false
    var ready: Bool { preview.num("total") > 0 && preview.num("ready") == preview.num("total") }
    var canEject: Bool {
        volume.flag("card") && devices[key(for: volume)] != nil && (!sourceDisconnected || !ejectError.isEmpty) && !ejected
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
        let items: [(URL, Bool)] = groups.prefix(5).compactMap { g in
            guard let f = g.files.first, let url = fileURL(for: f) else { return nil }
            return (url, g.str("kind") == "video")
        }
        DispatchQueue.global(qos: .utility).async {
            var images = [NSImage?](repeating: nil, count: items.count)
            let lock = NSLock()
            DispatchQueue.concurrentPerform(iterations: items.count) { idx in
                let (url, video) = items[idx]
                guard url.resolvingSymlinksInPath() == url else { return }
                var thumb: NSImage?
                if video {
                    let gen = AVAssetImageGenerator(asset: AVURLAsset(url: url))
                    gen.appliesPreferredTrackTransform = true
                    gen.maximumSize = CGSize(width: 220, height: 220)
                    let sem = DispatchSemaphore(value: 0)
                    let thumbLock = NSLock()
                    var generated: NSImage?
                    gen.generateCGImageAsynchronously(for: .zero) { image, _, _ in
                        if let image {
                            let img = NSImage(cgImage: image, size: .zero)
                            thumbLock.lock()
                            generated = img
                            thumbLock.unlock()
                        }
                        sem.signal()
                    }
                    if sem.wait(timeout: .now() + 5) == .timedOut {
                        gen.cancelAllCGImageGeneration()
                    }
                    thumbLock.lock()
                    thumb = generated
                    thumbLock.unlock()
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
        let k = key(for: v)
        guard !busy && !committing && v.flag("card") && !ejectingDevices.contains(k) else { return }
        guard devices[k] != nil else { return }
        let label = deviceTitle(v)
        idleNotice = ""
        ejectingDevices.insert(k)
        DispatchQueue.global(qos: .utility).async { [weak self, prefs] in
            let p = Self.worker(["eject"], prefs: prefs)
            let writer = Pipe()
            let out = Pipe()
            p.standardInput = writer
            p.standardOutput = out
            var ok = false
            if let data = try? JSONSerialization.data(withJSONObject: v) + Data([10]),
                (try? p.run()) != nil
            {
                try? writer.fileHandleForWriting.write(contentsOf: data)
                try? writer.fileHandleForWriting.close()
                let raw = out.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                if p.terminationStatus == 0,
                    let text = String(data: raw, encoding: .utf8),
                    text.contains("\"ejected\"")
                {
                    ok = true
                }
            }
            DispatchQueue.main.async {
                guard let self else { return }
                self.ejectingDevices.remove(k)
                if !ok {
                    self.idleNotice = "Couldn’t eject \(label). Eject in Finder before disconnecting."
                }
                if self.screen == .idle && !self.settings && !self.busy && !self.pending.isEmpty {
                    let next = self.pending.removeFirst()
                    self.scan(next)
                }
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
    private var rawVolumes = [String: J]()
    private var rawStats = [String: (used: Int64, total: Int64)]()
    private var cameraSettleTimers = [String: DispatchWorkItem]()
    private var cameraSettleFromLaunch = [String: Bool]()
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
    var busy: Bool { screen == .scan || screen == .transfer || ejecting || !ejectingDevices.isEmpty }
    var available: Bool {
        !chosen.isEmpty && !outOfServerSpace
            && !(selected.photosOn && !pics.isEmpty && !doc.str("photoError").isEmpty)
            && !(selected.videosOn && !movies.isEmpty && !doc.str("videoError").isEmpty)
    }
    func deviceTitle(_ v: J) -> String {
        let cam = v.str("camera")
        return cam.isEmpty ? v.str("name") : prettyCamera(cam)
    }
    func slotCount(_ v: J) -> Int {
        (v["slots"] as? [J])?.count ?? 1
    }
    func key(for v: J) -> String {
        let group = v.str("usb_group")
        return (!group.isEmpty && v.flag("card")) ? ("camera://" + group) : v.str("path")
    }
    func volumeContainsMount(_ v: J, path: String) -> Bool {
        if v.str("path") == path { return true }
        return (v["slots"] as? [J])?.contains(where: { $0.str("path") == path }) == true
    }
    func fileURL(for f: J) -> URL? {
        if let slots = volume["slots"] as? [J],
            let idx = (f["slot"] as? NSNumber)?.intValue,
            idx >= 0 && idx < slots.count
        {
            let diskRel = f.str("disk_rel").isEmpty ? f.str("rel") : f.str("disk_rel")
            let base = slots[idx].str("path")
            guard !base.isEmpty && !diskRel.isEmpty else { return nil }
            return URL(fileURLWithPath: base).appendingPathComponent(diskRel)
        }
        let base = volume.str("path")
        let rel = f.str("rel")
        guard !base.isEmpty && !rel.isEmpty else { return nil }
        return URL(fileURLWithPath: base).appendingPathComponent(rel)
    }
    var title: String {
        let model = doc.str("model")
        if !model.isEmpty { return prettyCamera(model) }
        return deviceTitle(volume)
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
    static func volumeUsage(_ url: URL) -> (used: Int64, total: Int64)? {
        guard
            let vals = try? url.resourceValues(forKeys: [
                .volumeTotalCapacityKey, .volumeAvailableCapacityKey,
            ]),
            let total = vals.volumeTotalCapacity, total > 0
        else { return nil }
        let avail = vals.volumeAvailableCapacity ?? total
        return (Int64(max(0, total - avail)), Int64(total))
    }
    private func rebuildDevices() {
        var grouped = [String: [J]]()
        for raw in rawVolumes.values {
            let k = key(for: raw)
            grouped[k, default: []].append(raw)
        }
        var nextDevices = [String: J]()
        var nextCaps = [String: String]()
        for (k, items) in grouped {
            let sorted = items.sorted {
                let l0 = Int($0.num("lun"))
                let l1 = Int($1.num("lun"))
                return l0 != l1 ? l0 < l1 : $0.str("path") < $1.str("path")
            }
            if sorted.count == 1 {
                nextDevices[k] = sorted[0]
            } else {
                let cam = sorted.first(where: { !$0.str("camera").isEmpty })?.str("camera") ?? ""
                let expected = max(
                    sorted.count,
                    Int(sorted.map { $0.num("expected_slots") }.max() ?? 1))
                nextDevices[k] = [
                    "path": k,
                    "card": sorted.allSatisfy { $0.flag("card") },
                    "uuid": sorted.map { $0.str("uuid") }.joined(separator: "+"),
                    "node": sorted[0].str("node"),
                    "dev": 0,
                    "writable": sorted.allSatisfy { $0.flag("writable") },
                    "name": cam.isEmpty ? sorted[0].str("name") : cam,
                    "camera": cam,
                    "usb_group": sorted[0].str("usb_group"),
                    "expected_slots": expected,
                    "slots": sorted,
                ]
            }
            var sumUsed: Int64 = 0
            var sumTotal: Int64 = 0
            for slot in sorted {
                if let u = rawStats[slot.str("path")] {
                    sumUsed += u.used
                    sumTotal += u.total
                }
            }
            if sumTotal > 0 {
                var cap = "\(amount(Double(sumUsed))) used of \(amount(Double(sumTotal)))"
                if sorted.count > 1 { cap += " · \(sorted.count) cards" }
                nextCaps[k] = cap
            }
        }
        devices = nextDevices
        capacities = nextCaps
        reviews = reviews.filter { nextDevices[$0.key] != nil }
        lastSelection = lastSelection.filter { nextDevices[$0.key] != nil }
        var seenPending = Set<String>()
        var updatedPending = [J]()
        for item in pending {
            let k = key(for: item)
            guard let live = nextDevices[k], !seenPending.contains(k) else { continue }
            seenPending.insert(k)
            updatedPending.append(live)
        }
        pending = updatedPending
    }
    private func autoTrigger(_ k: String, auto: Bool, fromLaunch: Bool) {
        cameraSettleTimers[k]?.cancel()
        cameraSettleTimers[k] = nil
        cameraSettleFromLaunch[k] = nil
        guard auto, fromLaunch || prefs.scanOnConnect, let dev = devices[k], dev.flag("card") else { return }
        if screen == .idle && !settings && !busy {
            scan(dev)
        } else {
            if let idx = pending.firstIndex(where: { key(for: $0) == k }) {
                pending[idx] = dev
            } else if screen == .done || key(for: volume) != k {
                pending.append(dev)
            }
            if !settings { onShow() }
        }
    }
    var probes = [String: UUID]()
    func detect(_ u: URL, auto: Bool, fromLaunch: Bool = false) {
        guard configured && Self.dependencies else { return }
        let path = u.path
        guard u.deletingLastPathComponent().path == "/Volumes", !u.lastPathComponent.hasPrefix("."),
            rawVolumes[path] == nil
        else { return }
        let token = UUID()
        probes[path] = token
        DispatchQueue.global(qos: .utility).async { [weak self, prefs] in
            guard let self else { return }
            defer {
                DispatchQueue.main.async { [weak self] in
                    if self?.probes[path] == token { self?.probes[path] = nil }
                }
            }
            guard let info = try? u.resourceValues(forKeys: [.volumeIsLocalKey]),
                info.volumeIsLocal == true,
                Self.isExternalCandidate(u)
            else { return }
            guard let v = Agent.request(["probe", path], prefs: prefs)?["vol"] as? J else { return }
            let usage = Self.volumeUsage(u)
            DispatchQueue.main.async { [weak self] in
                guard let self, self.probes[path] == token && self.rawVolumes[path] == nil else { return }
                self.rawVolumes[path] = v
                if let usage { self.rawStats[path] = usage }
                self.rebuildDevices()
                let k = self.key(for: v)
                guard let dev = self.devices[k] else { return }
                if self.screen == .choose && self.key(for: self.volume) == k && !self.busy {
                    self.reviews[k] = nil
                    self.scan(dev)
                    return
                }
                if self.screen == .transfer && self.key(for: self.volume) == k {
                    self.shouldEject = false
                }
                if self.screen == .done && self.key(for: self.volume) == k {
                    self.reviews[k] = nil
                    self.ejected = false
                    self.ejectError = ""
                    self.sourceDisconnected = false
                }
                if auto && dev.flag("card") {
                    let expected = max(1, Int(dev.num("expected_slots")))
                    let mounted = self.slotCount(dev)
                    if !dev.str("usb_group").isEmpty && mounted < expected {
                        self.cameraSettleTimers[k]?.cancel()
                        let work = DispatchWorkItem { [weak self] in
                            self?.autoTrigger(k, auto: auto, fromLaunch: fromLaunch)
                        }
                        self.cameraSettleTimers[k] = work
                        self.cameraSettleFromLaunch[k] = fromLaunch
                        DispatchQueue.main.asyncAfter(deadline: .now() + 2.0, execute: work)
                    } else {
                        self.autoTrigger(k, auto: auto, fromLaunch: fromLaunch)
                    }
                }
            }
        }
    }
    func unmount(_ path: String) {
        let affectedKey = rawVolumes[path].map { key(for: $0) }
        rawVolumes[path] = nil
        rawStats[path] = nil
        probes[path] = nil
        if let k = affectedKey {
            cameraSettleTimers[k]?.cancel()
            cameraSettleTimers[k] = nil
            cameraSettleFromLaunch[k] = nil
            reviews[k] = nil
            lastSelection[k] = nil
        }
        rebuildDevices()
        idleNotice = ""
        if volumeContainsMount(volume, path: path) { sourceDisconnected = true }
        if volumeContainsMount(volume, path: path) {
            if screen == .choose {
                if settings {
                    doc = [:]
                    volume = [:]
                    detail = ""
                    receipt = ""
                    status = [:]
                    reviewing = false
                    confirmMovePrompt = false
                    thumbnailGeneration = UUID()
                    thumbnails = []
                    screen = .idle
                } else {
                    reset()
                }
            } else if screen == .scan || screen == .transfer {
                if !committing { cancel() }
                if !committing {
                    stoppedByUser = false
                    detail = "Device disconnected. No originals were removed."
                    screen = .error
                }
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
        let prevKey = key(for: volume)
        if !prevKey.isEmpty {
            cameraSettleTimers[prevKey]?.cancel()
            cameraSettleTimers[prevKey] = nil
            cameraSettleFromLaunch[prevKey] = nil
        }
        cancel()
        screen = .idle
        doc = [:]
        volume = [:]
        settings = false
        reviewing = false
        stoppedByUser = false
        completedHeld = []
        detail = ""
        receipt = ""
        status = [:]
        pauseRequested = false
        ignoringStalePause = false
        confirmMovePrompt = false
        idleNotice = ""
        thumbnailGeneration = UUID()
        thumbnails = []
        if !pending.isEmpty {
            let v = pending.removeFirst()
            scan(v)
        } else {
            onHide()
        }
    }
    func stopTransfer() {
        guard !committing else { return }
        cancel()
        pauseRequested = false
        ignoringStalePause = false
        confirmMovePrompt = false
        reviewing = false
        stoppedByUser = true
        detail = "Originals were kept. Some files may already be on \(prefs.serverName). Scan again to check what remains."
        screen = .error
        onShow()
    }
    private func restartScan(_ live: J) {
        release()
        screen = .idle
        scan(live)
    }
    func scan(_ v: J) {
        let k = key(for: v)
        guard !settings && !busy && !committing, let live = devices[k] else { return }
        cameraSettleTimers[k]?.cancel()
        cameraSettleTimers[k] = nil
        cameraSettleFromLaunch[k] = nil
        reviews[k] = nil
        lastSelection[k] = nil
        settings = false
        reviewing = false
        stoppedByUser = false
        completedHeld = []
        doc = [:]
        volume = live
        sourceDisconnected = false
        ejected = false
        receipt = ""
        idleNotice = ""
        confirmMovePrompt = false
        prepare = prefs.prepare
        selected = prefs.media
        screen = .scan
        pending.removeAll { key(for: $0) == k }
        status = ["phase": "Looking for photos and videos"]
        refreshLinkState()
        onShow()
        run(["scan"], live)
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
        let k = key(for: v)
        guard !settings && !busy && !committing, let device = devices[k] else { return }
        cameraSettleTimers[k]?.cancel()
        cameraSettleTimers[k] = nil
        cameraSettleFromLaunch[k] = nil
        guard let saved = reviews[k] else {
            scan(device)
            return
        }
        volume = device
        sourceDisconnected = false
        ejected = false
        reviewing = false
        stoppedByUser = false
        prepare = prefs.prepare
        doc = saved
        loadFilm()
        selectAvailable(choice ?? lastSelection[k] ?? prefs.media)
        receipt = ""
        detail = ""
        settings = false
        idleNotice = ""
        confirmMovePrompt = false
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
        reviews[key(for: volume)] = nil
        let liveActive = LibraryLink.active
        lightroomActive = liveActive
        lightroomMode = LibraryLink.mode
        moving = move
        reviewing = false
        stoppedByUser = false
        completedHeld = doc["held"] as? [String] ?? []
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
        ignoringStalePause = false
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
        pauseRequested = false
        ignoringStalePause = false
        stoppedByUser = false
        confirmMovePrompt = false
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
                if ignoringStalePause && !pauseRequested {
                    // Ignore delayed Paused event already in flight when user pressed Resume.
                    return
                }
                pauseRequested = true
            } else if row.str("phase") == "Copying" {
                ignoringStalePause = false
            } else {
                pauseRequested = false
                ignoringStalePause = false
            }
            if row.str("phase") == "Copying", row.num("speed") > 0 {
                progress = Array((progress + [row.num("speed")]).suffix(65))
            }
            status = row
        case "receipt": receipt = row.str("receipt")
        case "scan":
            let k = key(for: volume)
            if let live = devices[k], slotCount(live) != slotCount(volume) {
                restartScan(live)
                return
            }
            doc = row["doc"] as? J ?? [:]
            if let sp = doc["serverSpace"] as? J {
                if sp["free"] != nil {
                    serverFreeBytes = sp.num("free")
                    hasServerSpace = true
                }
            }
            selectAvailable(selected)
            loadFilm()
            if groups.isEmpty {
                reviews[k] = nil
                lastSelection[k] = nil
            } else {
                reviews[k] = doc
                lastSelection[k] = selected
            }
            NSLog("Review ready with %d photos and %d videos", pics.count, movies.count)
            screen = .choose
            release()
            refreshLinkState()
            onShow()
        case "commit":
            guard moving, screen == .transfer, devices[key(for: volume)] != nil, let pipe = input else {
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
            let k = key(for: volume)
            if let updated = row["doc"] as? J, !sourceDisconnected, devices[k] != nil {
                doc = updated
                if groups.isEmpty {
                    reviews[k] = nil
                    lastSelection[k] = nil
                } else {
                    reviews[k] = updated
                    lastSelection[k] = otherMedia ?? selected
                }
            }
            release()
            committing = false
            pauseRequested = false
            confirmMovePrompt = false
            screen = .done
            refreshLinkState()
            awaiting = awaiting && row.str("lightroomError").isEmpty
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
