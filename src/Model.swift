import AppKit
import SwiftUI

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
    @Published var host = UserDefaults.standard.string(forKey: "host") ?? ""
    @Published var library = UserDefaults.standard.string(forKey: "library") ?? "/mnt/user/FTPDropbox"
    @Published var excluded = UserDefaults.standard.string(forKey: "excluded") ?? ""
    @Published var setupError = ""
    private var generation = UUID()
    var configured: Bool { !(UserDefaults.standard.string(forKey: "host") ?? "").isEmpty }
    static var prefix: String {
        FileManager.default.isExecutableFile(atPath: "/opt/homebrew/bin/python3") ? "/opt/homebrew" : "/usr/local"
    }
    static var dependencies: Bool {
        ["python3","exiftool"].allSatisfy {FileManager.default.isExecutableFile(atPath: prefix + "/bin/" + $0)}
    }
    func discover() {
        for url in FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys: nil, options: []) ?? [] {
            detect(url, auto: true)
        }
    }
    func configure() {
        let prefs = UserDefaults.standard
        let values = [("host",host), ("library",library), ("excluded",excluded)]
        guard values.contains(where: { (prefs.string(forKey: $0.0) ?? "") != $0.1 }) else {
            settings = false
            if !pending.isEmpty && screen == .idle {reset()}
            else if screen == .idle { health() }
            return
        }
        for (key, value) in values { prefs.set(value, forKey:key) }
        generation = UUID()
        testing = false
        devices.removeAll()
        reviews.removeAll()
        lastSelection.removeAll()
        pending.removeAll()
        probes.removeAll()
        settings = false
        doc = [:]
        volume = [:]
        screen = .idle
        health()
        discover()
    }
    func dismissSettings(save: Bool) {
        setupError = ""
        if !save {
            host = UserDefaults.standard.string(forKey:"host") ?? ""
            library = UserDefaults.standard.string(forKey:"library") ?? "/mnt/user/FTPDropbox"
            excluded = UserDefaults.standard.string(forKey:"excluded") ?? ""
            settings = false
            if screen == .idle && !pending.isEmpty {reset()}
            return
        }
        host = host.trimmingCharacters(in:.whitespacesAndNewlines)
        library = library.trimmingCharacters(in:.whitespacesAndNewlines)
        guard host.range(of: #"^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*$"#, options:.regularExpression) != nil else {
            setupError = "Enter an SSH alias or user@host."
            return
        }
        guard library.hasPrefix("/"), (library as NSString).lastPathComponent == "FTPDropbox",
              !(library as NSString).pathComponents.contains("..") else {
            setupError = "Use an absolute server path ending in /FTPDropbox."
            return
        }
        let ids = excluded.split(separator:",").map { $0.trimmingCharacters(in:.whitespaces) }
        guard ids.allSatisfy({ UUID(uuidString:$0) != nil }) else {
            setupError = "Use a comma-separated list of volume UUIDs."
            return
        }
        guard Self.dependencies else {
            setupError = "Install Python 3 and ExifTool with Homebrew."
            return
        }
        configure()
        if screen == .choose { selectAvailable(preferred) }
    }
    private var testing = false
    func health() {
        guard Self.dependencies else {online = "Install Python 3 and ExifTool"; return}
        guard configured else {online = "Set up your server in Settings"; return}
        guard !testing else { return }
        let requested = generation
        testing = true
        online = "Checking server…"
        DispatchQueue.global(qos: .utility).async {
            let p = Agent.worker(["health"])
            let out = Pipe()
            p.standardOutput = out
            var success = false
            do {
                try p.run()
                let bytes = out.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                if let obj = try? JSONSerialization.jsonObject(with: bytes) as? J {
                    success = obj.flag("reachable")
                    if !success {NSLog("Server health check failed: %@",obj.str("message"))}
                } else {NSLog("Health helper exit %d",p.terminationStatus)}
            } catch {NSLog("Could not start helper: %@",error.localizedDescription)}
            let msg = success ? "FTPDropbox is reachable" : "Check SSH access and the library path"
            DispatchQueue.main.async {
                guard requested == self.generation else {return}
                self.online = msg
                self.testing = false
                NSLog("Move & Copy connectivity check: %@", msg)
            }
        }
    }
    @Published var settings = false
    @Published var selected: Mode = .both
    @Published var preferred =
        Mode(rawValue: UserDefaults.standard.object(forKey: "media") as? Int ?? 2) ?? .both
    { didSet { UserDefaults.standard.set(preferred.rawValue, forKey: "media") } }
    @Published var graph = UserDefaults.standard.object(forKey: "graph") as? Bool ?? true {
        didSet { UserDefaults.standard.set(graph, forKey: "graph") }
    }
    @Published var time = UserDefaults.standard.object(forKey: "eta") as? Bool ?? true {
        didSet { UserDefaults.standard.set(time, forKey: "eta") }
    }
    @Published var status: J = [:]
    @Published var receipt = ""
    @Published var progress = [Double]()
    @Published var result: J = [:]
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
    var bytes: Double {
        chosen.flatMap { $0.files }.reduce(0) { $0 + (($1["sig"] as? [NSNumber])?[2].doubleValue ?? 0) }
    }
    var busy: Bool { screen == .scan || screen == .transfer }
    var available: Bool {
        !chosen.isEmpty && !(selected.videosOn && !movies.isEmpty && !doc.str("videoError").isEmpty)
    }
    var title: String {
        let model = doc.str("model")
        if model == "ILCE-7RM6" { return "Sony α7R VI" }
        return model.isEmpty ? volume.str("name") : model
    }
    static func worker(_ args: [String]) -> Process {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: prefix + "/bin/python3")
        let prefs = UserDefaults.standard
        var env = ProcessInfo.processInfo.environment
        env["MC_HOST"] = prefs.string(forKey:"host") ?? ""
        env["MC_LIBRARY"] = prefs.string(forKey:"library") ?? ""
        env["MC_EXCLUDED"] = prefs.string(forKey:"excluded") ?? ""
        p.environment = env
        p.arguments =
            ["-I", "-B", "-u", Bundle.main.resourceURL!.appendingPathComponent("engine.py").path] + args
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
        DispatchQueue.global(qos: .utility).async {
            defer { DispatchQueue.main.async { if self.probes[path] == token { self.probes[path] = nil } } }
            guard let info = try? u.resourceValues(forKeys: [.volumeIsLocalKey]), info.volumeIsLocal == true
            else { return }
            let p = Agent.worker(["probe", path])
            let out = Pipe()
            p.standardOutput = out
            guard (try? p.run()) != nil else { return }
            let data = out.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            guard let row = try? JSONSerialization.jsonObject(with: data) as? J, let v = row["vol"] as? J
            else { return }
            DispatchQueue.main.async {
                guard self.probes[path] == token && self.devices[path] == nil else { return }
                self.devices[path] = v
                if auto {
                    if self.screen == .idle && !self.settings {
                        self.scan(v)
                    } else {
                        self.pending.append(v)
                        self.onShow()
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
        guard !committing else { return }
        cancel()
        screen = .idle
        doc = [:]
        volume = [:]
        settings = false
        detail = ""
        receipt = ""
        status = [:]
        if !pending.isEmpty {
            let v = pending.removeFirst()
            scan(v)
        } else {
            onHide()
        }
    }
    func scan(_ v: J) {
        guard !busy && !committing && devices[v.str("path")] != nil else { return }
        reviews[v.str("path")] = nil
        lastSelection[v.str("path")] = nil
        settings = false
        doc = [:]
        volume = v
        sourceDisconnected = false
        receipt = ""
        selected = preferred
        screen = .scan
        pending.removeAll { $0.str("path") == v.str("path") }
        status = ["phase": "Looking for photos and videos"]
        onShow()
        run(["scan"], v)
    }
    func selectAvailable(_ choice: Mode) {
        if pics.isEmpty && !movies.isEmpty { selected = .videos }
        else if movies.isEmpty && !pics.isEmpty { selected = .photos }
        else { selected = choice }
    }
    func review(_ v: J, choice: Mode? = nil) {
        let path = v.str("path")
        guard !busy && !committing, let device = devices[path] else { return }
        guard let saved = reviews[path] else { scan(device); return }
        volume = device
        sourceDisconnected = false
        doc = saved
        selectAvailable(choice ?? lastSelection[path] ?? preferred)
        receipt = ""
        detail = ""
        settings = false
        screen = .choose
        NSLog("Reopened review with %d photos and %d videos", pics.count, movies.count)
        onShow()
    }
    func retryVideos() {
        guard screen == .choose, !doc.str("videoError").isEmpty else { return }
        screen = .scan
        status = ["phase": "Checking videos on Unraid"]
        run(["check-videos"], doc)
    }
    var otherMedia: Mode? {
        if selected == .videos && !pics.isEmpty { return .photos }
        if selected == .photos && !movies.isEmpty { return .videos }
        return nil
    }
    func begin(_ move: Bool) {
        guard screen == .choose && available && (!move || volume.flag("writable")) else { return }
        reviews[volume.str("path")] = nil
        moving = move
        screen = .transfer
        status = ["phase": "Checking FTPDropbox"]
        progress = []
        receipt = ""
        detail = ""
        run([move ? "move" : "copy", selected.key], doc)
    }
    func fail(_ msg: String) {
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
        case "progress":
            if row.str("phase") == "Copying", row.num("speed") > 0 {
                progress = Array((progress + [row.num("speed")]).suffix(65))
            }
            status = row
        case "receipt": receipt = row.str("receipt")
        case "scan":
            doc = row["doc"] as? J ?? [:]
            selectAvailable(selected)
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
            onShow()
        case "error": fail(row.str("message"))
        default: break
        }
    }
    func run(_ args: [String], _ data: J) {
        let id = UUID()
        serial = id
        let p = Self.worker(args)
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
