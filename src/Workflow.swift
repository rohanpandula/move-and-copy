import AppKit
import NetFS
import SwiftUI
import UserNotifications

// Independent library integrations must describe the exact route they serve.
// A different host or library never receives commands meant for this plug-in.
enum HistoryTab: String, CaseIterable {
    case history = "Recent Imports"
    case health = "Library Health"
}

final class HistoryRouter: ObservableObject {
    @Published var tab: HistoryTab
    init(_ tab: HistoryTab = .history) { self.tab = tab }
}

enum LibraryLink {
    static let support: URL = {
        if let custom = ProcessInfo.processInfo.environment["MC_SUPPORT_DIR"], !custom.isEmpty {
            return URL(fileURLWithPath: custom, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(
            "Library/Application Support")
    }()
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
        let limit: Double =
            ["monitor","refresh"].contains(op) ? 650 : op == "backup" ? 1810 : ["retry","apply-decisions"].contains(op) ? 280 : op == "health" ? 120 : 25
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
    static let arrival = Notification.Name("CardReceiptCompleted")
    static let checked = Notification.Name("LibraryCheckCompleted")
    static var supportsHistory: Bool { profile.flag("history") }
    static var hasOpenAlerts: Bool {
        guard let data = try? Data(contentsOf: state.appendingPathComponent("decisions.json")),
            let obj = try? JSONSerialization.jsonObject(with: data) as? J,
            let open = obj["open_alerts"] as? J
        else { return false }
        return !open.isEmpty
    }
    static func applyPendingDecisions(_ prefs: Preferences) -> Bool {
        guard supportsHistory, matches(prefs), hasOpenAlerts else { return false }
        return call("apply-decisions").int("applied") > 0
    }
    static func inspect(_ prefs: Preferences) {
        guard supportsHistory, matches(prefs) else { return }
        if prefs.repairLibrary, active, let url = URL(string: profile.str("share")),
            url.scheme == "smb", url.host?.lowercased() == prefs.hostName.lowercased(),
            url.user == nil, url.password == nil, url.pathComponents.count == 2,
            url.lastPathComponent == prefs.libraryName,
            !FileManager.default.fileExists(atPath: "/Volumes/" + prefs.libraryName)
        {
            let options = NSMutableDictionary(dictionary: ["UIOption": "NoUI"])
            _ = NetFSMountURLSync(url as CFURL, nil, nil, nil, options, nil, nil)
        }
        let flags = [
            "repair": prefs.repairLibrary, "identity": prefs.checkReplacements,
            "telegram": prefs.telegramDecisions,
        ]
        guard let data = try? JSONEncoder().encode(flags) else { return }
        _ = call("monitor", String(decoding: data, as: UTF8.self))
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
    var bytes: Double = 0
    var elapsed: Double = 0
    init(_ url: URL) {
        id = url
        guard let lines = try? String(contentsOf: url, encoding: .utf8).split(separator: "\n"),
            let first = lines.first, let last = lines.last
        else { return }
        header = (try? JSONSerialization.jsonObject(with: Data(first.utf8)) as? J) ?? [:]
        if let tail = try? JSONSerialization.jsonObject(with: Data(last.utf8)) as? J {
            complete = tail.flag("complete")
            bytes = tail.num("bytes")
            elapsed = tail.num("elapsed")
        }
    }
    var title: String {
        let model = header.str("model")
        return model.isEmpty ? header.str("device") : prettyCamera(model)
    }
    var date: String {
        let raw = String(id.lastPathComponent.prefix(17))
        let parts = raw.split(separator: "_")
        if parts.count == 2, parts[0].count == 10, parts[1].count == 6 {
            let t = parts[1]
            let hh = t.prefix(2)
            let mm = t.dropFirst(2).prefix(2)
            return "\(parts[0]) \(hh):\(mm)"
        }
        return raw.replacingOccurrences(of: "_", with: " ")
    }
    var summaryLine: String {
        summaryLine(active: false)
    }
    func summaryLine(active: Bool) -> String {
        let server = header.str("server")
        let prefix = server.isEmpty ? [date] : [date, server]
        guard complete else {
            return (prefix + [active ? "In progress" : "Incomplete"]).joined(separator: " · ")
        }
        let n = header.int("count")
        var parts = prefix + [n == 1 ? "1 file" : "\(n) files"]
        if bytes > 0 { parts.append(amount(bytes)) }
        if elapsed > 0 { parts.append(formatDuration(elapsed)) }
        if bytes == 0 && elapsed == 0 { parts[parts.count - 1] += " verified" }
        return parts.joined(separator: " · ")
    }
}

struct LibraryPane: View {
    let prefs: Preferences
    var history: Bool
    var activeReceipt = ""
    @State private var report: J = [:]
    @State private var latest: J = [:]
    @State private var ledger: J = [:]
    @State private var recent = [ReceiptSummary]()
    @State private var loading = false
    @State private var review = false
    @State private var checking = false
    @State private var backup = ""
    @State private var backupReceipt: URL?
    @State private var retrying = ""
    @State private var failure = ""
    @State private var resettingMuted = false
    @State private var updated: Date?
    private var connected: Bool { LibraryLink.matches(prefs) }
    func refresh(check: Bool = false) {
        guard !loading else { return }
        loading = true
        DispatchQueue.global(qos: .utility).async {
            let items = LibraryLink.receipts().prefix(50).map(ReceiptSummary.init)
            if check && connected && LibraryLink.supportsHistory {
                _ = LibraryLink.call("refresh")
            }
            let info = !history && connected ? LibraryLink.call("health") : [:]
            let tracked = connected && LibraryLink.supportsHistory
            let snapshot = tracked ? LibraryLink.call("history") : [:]
            var progress: J = [:]
            if !history && connected && !tracked,
                let job = items.first(where: {
                    $0.complete && $0.header.str("library") == prefs.library
                        && $0.header.str("sorted") == prefs.sorted
                        && $0.header.str("server").lowercased() == prefs.serverName.lowercased()
                        && $0.header.str("prepare") == "1"
                })
            {
                progress = LibraryLink.call("status", job.id.lastPathComponent)
                progress["camera"] = job.title
            }
            let latestJob = progress
            DispatchQueue.main.async {
                ledger = snapshot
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
        backup = ""
        backupReceipt = url
        DispatchQueue.global(qos: .utility).async {
            let info = LibraryLink.call("backup", url.lastPathComponent)
            DispatchQueue.main.async {
                checking = false
                guard backupReceipt == url else { return }
                backup =
                    info.int("count") > 0
                    ? "\(info.int("verified")) of \(info.int("count")) backup files verified by SHA-256."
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
                Text(history && !LibraryLink.supportsHistory ? "Receipts on this Mac" : prefs.libraryName + " on " + prefs.serverName)
                Spacer()
                if loading {
                    ProgressView().controlSize(.small)
                } else if let updated, !history || !LibraryLink.supportsHistory {
                    Text(updated, style: .time).foregroundStyle(.secondary)
                }
                Button {
                    refresh(check: true)
                } label: {
                    Image(systemName: "arrow.clockwise")
                }.disabled(loading).help("Refresh")
            }
        }.onAppear { refresh() }
            .onReceive(NotificationCenter.default.publisher(for: LibraryLink.checked)) { _ in refresh() }
        if connected && LibraryLink.supportsHistory {
            ShootList(ledger: ledger, history: history, loading: loading)
        }
        if history {
            Section(LibraryLink.supportsHistory ? "Recent receipts on this Mac" : "Imports") {
                if recent.isEmpty && !loading { Text("No receipts yet.") }
                ForEach(recent) { item in
                    let isActive = !activeReceipt.isEmpty && item.id.path == activeReceipt
                    HStack {
                        line(
                            item.complete
                                ? "checkmark.circle.fill"
                                : isActive ? "arrow.up.circle.fill" : "exclamationmark.triangle.fill",
                            item.title + " · " + item.header.str("operation"),
                            item.summaryLine(active: isActive),
                            !item.complete && !isActive)
                        Spacer()
                        Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([item.id]) }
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
                        "Lightroom Classic catalog · \(report.int("videoErrors")) video errors excluded",
                        xmp != "0")
                    let pending = report.int("pending")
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
                if latest.int("total") > 0 {
                    Section("Latest photo import · " + latest.str("camera")) {
                        LabeledContent(
                            "In Lightroom",
                            value: "\(latest.int("imported")) of \(latest.int("total"))"
                        )
                        LabeledContent(
                            "Previews ready",
                            value: "\(latest.int("ready")) of \(latest.int("total"))")
                        Button("Open Lightroom Classic") { LibraryLink.open() }
                    }
                }
                Section("Backup") {
                    LabeledContent(
                        "Last successful run",
                        value: report.str("lastBackup").isEmpty ? "Unavailable" : report.str("lastBackup"))
                    if let item = recent.first(where: {
                        $0.complete && $0.header.str("library") == prefs.library
                            && $0.header.str("sorted") == prefs.sorted
                            && $0.header.str("server").lowercased() == prefs.serverName.lowercased()
                    }) {
                        HStack {
                            Text(item.title + " · " + item.date)
                            Spacer()
                            Button(checking ? "Checking…" : "Verify Backup") { check(item.id) }.disabled(
                                checking)
                        }
                        if !checking && !backup.isEmpty && backupReceipt == item.id { Text(backup) }
                    }
                }
                if ledger.int("mutedCount") > 0 {
                    Section("Telegram alerts") {
                        HStack {
                            Text("\(ledger.int("mutedCount")) muted or snoozed alert" + (ledger.int("mutedCount") == 1 ? "" : "s"))
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button(resettingMuted ? "Resetting…" : "Reset Muted Alerts") {
                                resettingMuted = true
                                DispatchQueue.global(qos: .utility).async {
                                    _ = LibraryLink.call("reset-muted")
                                    DispatchQueue.main.async {
                                        resettingMuted = false
                                        refresh()
                                    }
                                }
                            }.disabled(resettingMuted)
                        }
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

private struct ShootList: View {
    let ledger: J
    let history: Bool
    let loading: Bool
    var body: some View {
        let shoots = ledger["shoots"] as? [J] ?? []
        let issues = ledger["issues"] as? [String] ?? []
        let date = Date(timeIntervalSince1970: ledger.num("updated"))
        let stale = ledger.flag("offline") || Date().timeIntervalSince(date) > 900
        if !issues.isEmpty || ledger.flag("deliveryFailed") {
            Section("Needs attention") {
                ForEach(issues, id: \.self) { label in
                    Label(label, systemImage: "exclamationmark.triangle").textSelection(.enabled)
                }
                if ledger.flag("deliveryFailed") {
                    Text("Telegram unavailable. Delivery will retry automatically.")
                }
            }.foregroundStyle(.orange)
        }
        Section {
            if ledger.num("updated") > 0 {
                LabeledContent(
                    stale ? "Last known results" : "Checked",
                    value: date.formatted(date: .abbreviated, time: .shortened)
                )
                .foregroundStyle(stale ? Color.orange : Color.secondary)
            }
            if let changes = ledger["changed"] as? [String], !changes.isEmpty {
                DisclosureGroup("Changed files · \(changes.count)") {
                    ForEach(changes, id: \.self) { Text($0).textSelection(.enabled) }
                }
            }
            if ledger.int("seeding") > 0 {
                Text("Building the file index · \(ledger.int("seeding")) remaining").foregroundStyle(
                    .secondary)
            }
            if shoots.isEmpty && !loading {
                Text(
                    ledger.num("updated") == 0
                        ? "Waiting for the first library check." : "No shoots recorded yet.")
            }
            ForEach(Array(shoots.prefix(history ? 50 : 1).enumerated()), id: \.offset) { _, shoot in
                ShootRow(shoot: shoot).id(shoot.str("title"))
            }
        } header: {
            Text(history ? "Shoots by date and camera" : "Latest shoot")
        }
    }
}

private struct ShootRow: View {
    let shoot: J
    @State private var expanded = false
    @State private var opening = false
    @State private var message = ""
    func count(_ key: String) -> Int { shoot.int(key) }
    func ratio(_ key: String, _ total: String = "photos") -> String { "\(count(key)) of \(count(total))" }
    var summary: String {
        var parts = [count("card") == 0 ? "FTP" : count("server") == 0 ? "Card" : "Card + FTP"]
        for (k, label) in [("photos", "photo"), ("videos", "video"), ("companions", "sidecar")]
        where count(k) > 0 {
            parts.append("\(count(k)) \(label)" + (count(k) == 1 ? "" : "s"))
        }
        return parts.joined(separator: " · ")
    }
    var state: String {
        if !(shoot["details"] as? [String] ?? []).isEmpty { return "Review" }
        if count("skipped") > 0 { return "\(count("skipped")) skipped" }
        if count("waiting") > 0 { return "Importing" }
        if count("imported") < count("photos") { return "Outside Lightroom" }
        if count("ready") < count("photos") { return "Check previews" }
        if count("pending") > 0 { return "XMP pending" }
        if count("backed") < count("files") {
            return count("photos") > 0 ? "Previews ready · Backup pending" : "Backup pending"
        }
        return count("photos") > 0 ? "Previews ready · Backed up" : "Backup verified"
    }
    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            LabeledContent("Originals on server", value: ratio("present", "files"))
            if count("card") > 0 { LabeledContent("Match card receipt", value: ratio("verified", "card")) }
            if count("photos") > 0 {
                LabeledContent("In Lightroom", value: ratio("imported"))
                let names = (shoot["presets"] as? [String] ?? []).joined(separator: ", ")
                if count("applied") > 0 {
                    LabeledContent("Preset applied", value: "\(count("applied")) · " + names)
                }
                if count("kept") > 0 { LabeledContent("Imported without preset", value: "\(count("kept"))") }
                if count("applied") + count("kept") < count("imported") {
                    LabeledContent(
                        "Preset history unavailable",
                        value: "\(count("imported")-count("applied")-count("kept"))")
                }
                LabeledContent(
                    "Previews · \(count("width")) px",
                    value: shoot.flag("cache") ? ratio("ready") : "Unavailable")
                if count("imported") > 0 {
                    LabeledContent(
                        "XMP for imported photos",
                        value: !shoot.flag("xmp")
                            ? "Check settings"
                            : count("pending") == 0 ? "No pending writes" : "\(count("pending")) pending")
                }
            }
            LabeledContent("Backup matches original · SHA-256", value: ratio("backed", "files"))
            ForEach(shoot["details"] as? [String] ?? [], id: \.self) {
                Text($0).foregroundStyle(.orange).textSelection(.enabled)
            }
            if !message.isEmpty { Text(message).font(.caption) }
            HStack {
                if count("imported") > 0 {
                    Button(opening ? "Opening…" : "Open in Lightroom") { openShoot() }.disabled(
                        opening || !LibraryLink.active)
                }
                Button("Show Folder") {
                    let url = URL(fileURLWithPath: LibraryLink.profile.str("sortedPath"))
                        .appendingPathComponent(shoot.str("date"))
                    if !NSWorkspace.shared.open(url) { message = "Reconnect the library share in Finder." }
                }
            }
        } label: {
            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text(shoot.str("title")).fontWeight(.medium).fixedSize(horizontal: false, vertical: true)
                    Text(summary).font(.callout).foregroundStyle(.secondary)
                }
                Spacer()
                Text(state).font(.callout).multilineTextAlignment(.trailing)
                    .foregroundStyle(state == "Review" ? Color.orange : Color.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }.padding(.vertical, 4)
        }
    }
    func openShoot() {
        opening = true
        message = ""
        DispatchQueue.global(qos: .utility).async {
            let ticket = LibraryLink.call("select", shoot.str("title")).str("ticket")
            if !ticket.isEmpty {
                DispatchQueue.main.async { LibraryLink.open() }
                for _ in 0..<90 {
                    Thread.sleep(forTimeInterval: 1)
                    let result = LibraryLink.read("selection-result")
                    if result == ticket + " selected" || result == ticket + " failed" { break }
                }
            }
            let ok = !ticket.isEmpty && LibraryLink.read("selection-result") == ticket + " selected"
            DispatchQueue.main.async {
                opening = false
                if !ok {
                    message =
                        "Couldn’t select this shoot. Check the active catalog and Library filters, or use Show Folder."
                }
            }
        }
    }
}

struct HistoryView: View {
    let prefs: Preferences
    @ObservedObject var router: HistoryRouter
    var activeReceipt = ""
    let close: () -> Void
    private var linked: Bool { LibraryLink.matches(prefs) }
    var body: some View {
        let effectiveTab: HistoryTab = linked ? router.tab : .history
        VStack(spacing: 0) {
            HStack {
                Text(effectiveTab.rawValue).font(.title2.bold())
                Spacer()
                if linked {
                    Picker("View", selection: $router.tab) {
                        ForEach(HistoryTab.allCases, id: \.self) { t in
                            Text(t.rawValue).tag(t)
                        }
                    }.pickerStyle(.segmented).labelsHidden().frame(width: 240)
                }
            }.padding(.horizontal, 22).padding(.top, 20).padding(.bottom, 10)
            Form {
                LibraryPane(prefs: prefs, history: effectiveTab == .history, activeReceipt: activeReceipt)
            }.formStyle(.grouped).id(effectiveTab)
            Divider()
            HStack {
                if effectiveTab == .history {
                    Button("Show Receipts Folder") {
                        let url = LibraryLink.base.appendingPathComponent("Receipts")
                        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
                        NSWorkspace.shared.open(url)
                    }
                }
                Spacer()
                Button("Close") { close() }.keyboardShortcut(.cancelAction)
            }.padding(.horizontal, 18).padding(.vertical, 13)
        }
        .frame(minWidth: 580, idealWidth: 640, minHeight: 440, idealHeight: 560)
        .background(Color(nsColor: .windowBackgroundColor))
    }
}
