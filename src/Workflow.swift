import AppKit
import SwiftUI
import UserNotifications

// Independent library integrations must describe the exact route they serve.
// A different host or library never receives commands meant for this plug-in.
enum LibraryLink {
    static let support = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(
        "Library/Application Support")
    static let base = support.appendingPathComponent("Move & Copy")
    static let state = base.appendingPathComponent("Lightroom")
    static let plugin = support.appendingPathComponent("Adobe/Lightroom/Modules/FTPDropbox.lrplugin")
    static let script = plugin.appendingPathComponent("bridge.py")
    static let profile: J = {
        guard let data = try? Data(contentsOf: plugin.appendingPathComponent("bridge.json")) else {
            return [:]
        }
        return (try? JSONSerialization.jsonObject(with: data) as? J) ?? [:]
    }()
    static func matches(_ prefs: Preferences) -> Bool {
        guard let route = profile["route"] as? [String], route == prefs.route else { return false }
        return FileManager.default.fileExists(atPath: script.path)
            && FileManager.default.isExecutableFile(atPath: profile.str("interpreter"))
    }
    static func read(_ name: String) -> String {
        (try? String(contentsOf: state.appendingPathComponent(name), encoding: .utf8)) ?? ""
    }
    static var mode: String { read("mode").trimmingCharacters(in: .whitespacesAndNewlines) }
    static var active: Bool { ["auto", "manual"].contains(mode) }
    static func call(_ op: String, _ file: String = "") -> J {
        let p = Process()
        let pipe = Pipe()
        p.executableURL = URL(fileURLWithPath: profile.str("interpreter"))
        p.arguments = ["-I", "-B", script.path, op, file]
        p.standardOutput = pipe
        guard (try? p.run()) != nil else { return ["error": "Unavailable"] }
        let limit: Double = op == "backup" ? 1810 : op == "retry" ? 280 : op == "health" ? 120 : 25
        let timeout = DispatchWorkItem { if p.isRunning { p.terminate() } }
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + limit, execute: timeout)
        defer { timeout.cancel() }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard p.terminationStatus == 0, let result = try? JSONSerialization.jsonObject(with: data) as? J
        else { return ["error": "Unavailable"] }
        return result
    }
    static let appURL = NSWorkspace.shared.urlForApplication(
        withBundleIdentifier: "com.adobe.LightroomClassicCC7")
    static func open() {
        if let appURL { NSWorkspace.shared.openApplication(at: appURL, configuration: .init()) }
    }
    static func receipts() -> [URL] {
        let items =
            (try? FileManager.default.contentsOfDirectory(
                at: base.appendingPathComponent("Receipts"), includingPropertiesForKeys: nil)) ?? []
        return items.filter { $0.pathExtension == "jsonl" }.sorted {
            $0.lastPathComponent > $1.lastPathComponent
        }
    }
    static func notify(_ name: String) {
        let content = UNMutableNotificationContent()
        content.title = "Ready to edit"
        content.body = "\(name) previews are ready in Lightroom Classic."
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        ) { _ in }
    }
}

struct PresetOptions: Equatable {
    var width = 2560
    var cameras = [String: String]()
    var choices = [String: String]()
    var names = [String]()
    static func load() -> Self {
        var result = Self()
        for line in LibraryLink.read("rules.tsv").split(separator: "\n") {
            let fields = line.components(separatedBy: "\t")
            if fields.count == 3 {
                result.cameras[fields[0]] = fields[1]
                result.choices[fields[0]] = fields[2]
            }
        }
        for line in LibraryLink.read("options.tsv").split(separator: "\n") {
            let fields = line.components(separatedBy: "\t")
            guard fields.count == 2 else { continue }
            if fields[0] == "width" {
                result.width = Int(fields[1]) ?? 2560
            } else if result.cameras[fields[0]] != nil {
                result.choices[fields[0]] = fields[1]
            }
        }
        result.names = Set(
            LibraryLink.read("presets.txt").components(separatedBy: "\n") + Array(result.choices.values)
        ).filter { !$0.isEmpty }.sorted()
        return result
    }
    func save() throws {
        var text = "width\t\(width)\n"
        for (key, value) in choices.sorted(by: { $0.key < $1.key }) {
            text += "\(key)\t\(value)\n"
        }
        try text.write(
            to: LibraryLink.state.appendingPathComponent("options.tsv"), atomically: true, encoding: .utf8
        )
    }
}

struct ReceiptSummary: Identifiable {
    let id: URL
    var header: J = [:]
    var complete = false
    init(_ url: URL) {
        id = url
        guard let lines = try? String(contentsOf: url, encoding: .utf8).split(separator: "\n"),
            let first = lines.first, let last = lines.last
        else { return }
        header = (try? JSONSerialization.jsonObject(with: Data(first.utf8)) as? J) ?? [:]
        complete =
            (try? JSONSerialization.jsonObject(with: Data(last.utf8)) as? J)?.flag("complete") == true
    }
    var title: String { header.str("model").isEmpty ? header.str("device") : header.str("model") }
    var date: String {
        String(id.lastPathComponent.prefix(17)).replacingOccurrences(of: "_", with: " ")
    }
}

struct LibraryPane: View {
    let prefs: Preferences
    var history: Bool
    @State private var report: J = [:]
    @State private var latest: J = [:]
    @State private var recent = [ReceiptSummary]()
    @State private var loading = false
    @State private var review = false
    @State private var checking = false
    @State private var backup = ""
    @State private var retrying = ""
    @State private var failure = ""
    @State private var updated: Date?
    private var connected: Bool { LibraryLink.matches(prefs) }
    func refresh() {
        guard !loading else { return }
        loading = true
        DispatchQueue.global(qos: .utility).async {
            let items = LibraryLink.receipts().prefix(50).map(ReceiptSummary.init)
            let info = !history && connected ? LibraryLink.call("health") : [:]
            var progress: J = [:]
            if !history && connected,
                let job = items.first(where: {
                    $0.complete && $0.header.str("library") == prefs.library
                        && $0.header.str("server") == prefs.serverName && $0.header.str("prepare") == "1"
                })
            {
                progress = LibraryLink.call("status", job.id.lastPathComponent)
                progress["camera"] = job.title
            }
            let latestJob = progress
            DispatchQueue.main.async {
                latest = latestJob
                recent = items
                report = info
                loading = false
                updated = Date()
            }
        }
    }
    func retry(_ file: String) {
        guard retrying.isEmpty else { return }
        retrying = file
        failure = ""
        DispatchQueue.global(qos: .utility).async {
            let ok = LibraryLink.call("retry", file).flag("success")
            DispatchQueue.main.async {
                retrying = ""
                if !ok { failure = "The conversion could not be confirmed. Check the TIFF service." }
                refresh()
            }
        }
    }
    func check(_ url: URL) {
        checking = true
        DispatchQueue.global(qos: .utility).async {
            let info = LibraryLink.call("backup", url.lastPathComponent)
            DispatchQueue.main.async {
                checking = false
                backup =
                    info.num("count") > 0
                    ? "\(Int(info.num("verified"))) of \(Int(info.num("count"))) backup files verified by SHA-256."
                    : "Backup check unavailable."
            }
        }
    }
    @ViewBuilder func line(_ icon: String, _ title: String, _ subtitle: String, _ warn: Bool = false)
        -> some View
    {
        HStack(spacing: 11) {
            Image(systemName: icon).foregroundStyle(warn ? .orange : .green).font(.title3)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).fontWeight(.medium)
                Text(subtitle).font(.callout).foregroundStyle(.secondary)
            }
        }.padding(.vertical, 3)
    }
    @ViewBuilder var body: some View {
        Section {
            HStack {
                Text(prefs.libraryName + " on " + prefs.serverName)
                Spacer()
                if loading {
                    ProgressView().controlSize(.small)
                } else if let updated {
                    Text(updated, style: .time).foregroundStyle(.secondary)
                }
                Button {
                    refresh()
                } label: {
                    Image(systemName: "arrow.clockwise")
                }.disabled(loading).help("Refresh")
            }
        }.onAppear { refresh() }
        if history {
            Section("Recent receipts on this Mac") {
                if recent.isEmpty && !loading { Text("No receipts yet.") }
                ForEach(recent) { item in
                    HStack {
                        line(
                            item.complete ? "checkmark.circle.fill" : "exclamationmark.triangle.fill",
                            item.title + " · " + item.header.str("operation"),
                            item.date + " · "
                                + (item.complete
                                    ? "\(Int(item.header.num("count"))) files verified" : "Incomplete"),
                            !item.complete)
                        Spacer()
                        Button("View Receipt") { NSWorkspace.shared.activateFileViewerSelecting([item.id]) }
                    }
                }
            }
        } else if !connected {
            Section {
                Text(
                    "No Lightroom or backup integration for this server. Transfer receipts are available in Recent Imports."
                )
            }
        } else if !loading {
            if report["error"] != nil {
                Section { Text("Library checks unavailable. Check the Lightroom plug-in and your drives.") }
            } else {
                let missing = report["missing"] as? [String]
                let tiffs = report["tiffs"] as? [String]
                let xmp = report.str("xmp")
                Section("Photo library") {
                    line(
                        xmp == "0" ? "checkmark.circle.fill" : "clock",
                        xmp == "0"
                            ? "No pending XMP saves"
                            : xmp == "unknown"
                                ? "XMP status unavailable" : "\(xmp) XMP writes need attention",
                        "Lightroom Classic catalog · \(Int(report.num("videoErrors"))) video errors excluded",
                        xmp != "0")
                    let pending = Int(report.num("pending"))
                    line(
                        pending == 0 ? "checkmark.circle.fill" : "clock",
                        pending == 0 ? "Import queue clear" : "\(pending) waiting to import",
                        LibraryLink.mode == "paused"
                            ? "Automatic imports paused"
                            : LibraryLink.mode == "manual"
                                ? "While Lightroom is open" : "Background imports enabled", pending > 0)
                    if let missing {
                        HStack {
                            line(
                                missing.isEmpty ? "checkmark.circle.fill" : "exclamationmark.triangle.fill",
                                missing.isEmpty
                                    ? "No missing originals" : "\(missing.count) missing originals",
                                "Dated RAW, JPEG and HEIF folders", !missing.isEmpty)
                            Spacer()
                            if !missing.isEmpty { Button(review ? "Hide" : "Review") { review.toggle() } }
                        }
                        if review {
                            ForEach(missing, id: \.self) { path in
                                Text(path).font(.caption).textSelection(.enabled)
                            }
                        }
                    } else {
                        Text("Originals check unavailable.")
                    }
                    if let tiffs {
                        if tiffs.isEmpty {
                            line("checkmark.circle.fill", "TIFF queue clear", "No Nikon conversions overdue.")
                        }
                        ForEach(tiffs, id: \.self) { file in
                            HStack {
                                line("exclamationmark.triangle.fill", "TIFF overdue", file, true)
                                Spacer()
                                Button(retrying == file ? "Retrying…" : "Retry") { retry(file) }.disabled(
                                    !retrying.isEmpty)
                            }
                        }
                        if !failure.isEmpty { Text(failure).foregroundStyle(.orange) }
                    } else {
                        Text("TIFF check unavailable.")
                    }
                }
                if latest.num("total") > 0 {
                    Section("Latest photo import · " + latest.str("camera")) {
                        LabeledContent(
                            "In Lightroom",
                            value: "\(Int(latest.num("imported"))) of \(Int(latest.num("total")))"
                        )
                        LabeledContent(
                            "Previews ready",
                            value: "\(Int(latest.num("ready"))) of \(Int(latest.num("total")))")
                        Button("Open Lightroom Classic") { LibraryLink.open() }
                    }
                }
                Section("Backup") {
                    LabeledContent(
                        "Last successful run",
                        value: report.str("lastBackup").isEmpty ? "Unavailable" : report.str("lastBackup"))
                    if let item = recent.first(where: {
                        $0.complete && $0.header.str("library") == prefs.library
                            && $0.header.str("server") == prefs.serverName
                    }) {
                        HStack {
                            Text(item.title + " · " + item.date)
                            Spacer()
                            Button(checking ? "Checking…" : "Verify Backup") { check(item.id) }.disabled(
                                checking)
                        }
                        if !backup.isEmpty { Text(backup) }
                    }
                }
            }
        }
    }
}

struct CameraPresetPicker: View {
    let names: [String]
    @Binding var choice: String
    @State private var showing = false
    @State private var query = ""
    @FocusState private var focused: Bool
    var body: some View {
        Button {
            query = ""
            showing = true
        } label: {
            HStack {
                Text(choice.isEmpty ? "None" : choice).lineLimit(1).truncationMode(.middle)
                Image(systemName: "chevron.up.chevron.down").font(.caption2.bold())
            }.frame(maxWidth: 238, alignment: .trailing).contentShape(Rectangle())
        }.help(choice.isEmpty ? "No preset" : choice)
            .popover(isPresented: $showing) {
                VStack(alignment: .leading, spacing: 8) {
                    TextField("Find a preset", text: $query).textFieldStyle(.roundedBorder).focused($focused)
                    let matches = names.filter { query.isEmpty || $0.localizedCaseInsensitiveContains(query) }
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 1) {
                            if query.isEmpty {
                                option("")
                                Divider()
                            }
                            ForEach(matches, id: \.self) { option($0) }
                            if matches.isEmpty {
                                Text("No matching presets").foregroundStyle(.secondary).padding()
                            }
                        }
                    }
                }.frame(width: 335, height: 315).padding(12).onAppear { focused = true }
            }
    }
    func option(_ value: String) -> some View {
        Button {
            choice = value
            showing = false
        } label: {
            HStack(spacing: 6) {
                Image(systemName: "checkmark").opacity(choice == value ? 1 : 0).foregroundStyle(
                    Color.accentColor)
                Text(value.isEmpty ? "None" : value).multilineTextAlignment(.leading)
                Spacer()
            }.padding(6).background(
                Color.primary.opacity(choice == value ? 0.07 : 0), in: RoundedRectangle(cornerRadius: 7)
            ).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
}
