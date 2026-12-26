import AppKit
import ServiceManagement
import SwiftUI

enum SettingsPage: String, CaseIterable {
    case history = "Recent Imports"
    case health = "Library Health"
    case laptop = "Laptop"
    case general = "General"
    case server = "Server"
    case folders = "Folders"
    case drives = "Drives"
    case transfers = "Transfers"
    case lightroom = "Lightroom"
    var symbol: String {
        switch self {
        case .health: "waveform.path.ecg"
        case .history: "clock"
        case .laptop: "laptopcomputer"
        case .general: "gearshape"
        case .server: "server.rack"
        case .folders: "folder"
        case .drives: "externaldrive"
        case .transfers: "arrow.left.arrow.right"
        case .lightroom: "camera.aperture"
        }
    }
}

struct ExternalDrive: Identifiable {
    let id: String
    let name: String
    let block: Set<String>
    let related: Set<String>

    static func connected() -> [Self] {
        let urls =
            (FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys: nil, options: []) ?? [])
            .filter { url in
                url.deletingLastPathComponent().path == "/Volumes"
                    && !url.lastPathComponent.hasPrefix(".")
                    && (try? url.resourceValues(forKeys: [.volumeIsLocalKey]))?.volumeIsLocal == true
                    && Agent.isExternalCandidate(url)
            }
        var found = [Self]()
        let lock = NSLock()
        DispatchQueue.concurrentPerform(iterations: urls.count) { idx in
            let url = urls[idx]
            guard let info = Agent.request(["identify", url.path], prefs: Preferences())?["vol"] as? J
            else { return }
            func ids(_ key: String) -> Set<String> {
                Set((info[key] as? [String] ?? []).compactMap { UUID(uuidString: $0)?.uuidString })
            }
            let drive = Self(
                id: url.path, name: info.str("name"), block: ids("block"), related: ids("related"))
            lock.lock()
            found.append(drive)
            lock.unlock()
        }
        return found.sorted { $0.name < $1.name }
    }
    func setIgnored(_ value: Bool, in draft: inout Preferences) {
        if value {
            draft.excluded.formUnion(block)
            for key in block { draft.driveNames[key] = name }
        } else {
            draft.excluded.subtract(related)
            for key in related { draft.driveNames.removeValue(forKey: key) }
        }
    }
}

final class SettingsRouter: ObservableObject {
    @Published var page: SettingsPage
    init(_ page: SettingsPage = .general) { self.page = page }
}

struct SettingsView: View {
    @State var draft: Preferences
    @ObservedObject var router: SettingsRouter
    var readOnly = false
    let finish: (Preferences?) -> Void
    init(draft: Preferences, page: SettingsPage, readOnly: Bool = false, finish: @escaping (Preferences?) -> Void) {
        _draft = State(initialValue: draft)
        self.router = SettingsRouter(page)
        self.readOnly = readOnly
        self.finish = finish
    }
    init(draft: Preferences, router: SettingsRouter, readOnly: Bool = false, finish: @escaping (Preferences?) -> Void) {
        _draft = State(initialValue: draft)
        self.router = router
        self.readOnly = readOnly
        self.finish = finish
    }
    private var page: SettingsPage { router.page }
    @State private var presets = PresetOptions.load()
    @State private var originalPresets = PresetOptions.load()
    @State private var error = ""
    @State private var testing = false
    @State private var testResult = ""
    @State private var passed = false
    @State private var drives = [ExternalDrive]()
    @State private var refreshing = false
    @State private var newID = ""
    @State private var login = LoginItem.active
    @State private var originalLogin = LoginItem.active
    @State private var pluginMode = LibraryLink.mode

    private static let support = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support")
    private static let plugin = support.appendingPathComponent(
        "Adobe/Lightroom/Modules/FTPDropbox.lrplugin")
    private var pages: [SettingsPage] {
        SettingsPage.allCases.filter {
            $0 != .lightroom || FileManager.default.fileExists(atPath: Self.plugin.path)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                VStack(spacing: 12) {
                    HStack(spacing: 12) {
                        CardArt(size: 38)
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Move & Copy").font(.headline)
                            Text(
                                "Version "
                                    + (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString")
                                        as? String ?? "")
                            )
                            .font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                    }.padding(.horizontal, 18).padding(.top, 22)
                    List(pages, id: \.self, selection: $router.page) { p in
                        Label {
                            Text(p.rawValue)
                        } icon: {
                            Image(systemName: p.symbol).foregroundStyle(
                                page == p ? Color.primary : Color.accentColor)
                        }.tag(p)
                    }.listStyle(.sidebar)
                }.frame(width: 187)
                Divider()
                VStack(alignment: .leading, spacing: 0) {
                    Text(page.rawValue).font(.title2.bold()).padding(.horizontal, 22).padding(.top, 20)
                    if readOnly && ![SettingsPage.history, .health].contains(page) {
                        Label("Transfer in progress — preference changes are locked.", systemImage: "lock.fill")
                            .font(.callout).foregroundStyle(.secondary)
                            .padding(.horizontal, 22).padding(.top, 6)
                    }
                    Form {
                        switch page {
                        case .history, .health:
                            LibraryPane(prefs: Preferences.load(), history: page == .history)
                        case .laptop: LaptopPane(automatic: $draft.watchExports, readOnly: readOnly)
                        case .general: general.disabled(readOnly)
                        case .server: server.disabled(readOnly)
                        case .folders: folders.disabled(readOnly)
                        case .transfers: transfers.disabled(readOnly)
                        case .drives: driveSettings.disabled(readOnly)
                        case .lightroom: lightroom.disabled(readOnly)
                        }
                    }.formStyle(.grouped).toggleStyle(.switch).id(page)
                }
            }
            Divider()
            HStack(spacing: 10) {
                if !error.isEmpty {
                    Label(error, systemImage: "exclamationmark.circle").foregroundStyle(.red).font(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                } else if readOnly {
                    Label("Transfer in progress — settings are read-only.", systemImage: "lock")
                        .foregroundStyle(.secondary).font(.callout)
                }
                Spacer()
                Button(readOnly ? "Close" : "Cancel") { finish(nil) }.keyboardShortcut(.cancelAction)
                if !readOnly {
                    Button("Save") { save() }.keyboardShortcut(.defaultAction)
                }
            }.padding(.horizontal, 18).padding(.vertical, 13)
        }
        .frame(minWidth: 708, idealWidth: 740, minHeight: 495, idealHeight: 650)
        .background(Color(nsColor: .windowBackgroundColor))
        .onChange(of: draft) { error = "" }
        .onChange(of: newID) { error = "" }
        .onChange(of: draft.route) { testResult = "" }
        .onChange(of: router.page, initial: true) { if page == .drives { refresh() } }
    }

    private func save() {
        let next = draft.normalized
        if let message = next.problem {
            error = message
            return
        }
        guard Agent.dependencies else {
            error = "Reinstall Move & Copy to restore the media helper."
            return
        }
        guard newID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            error = "Choose Add in Drives or clear the unsaved UUID."
            return
        }
        if login != originalLogin {
            do { try LoginItem.set(login) } catch {
                self.error = "Login item change failed. " + error.localizedDescription
                return
            }
        }
        if presets != originalPresets && LibraryLink.matches(next) {
            do { try presets.save() } catch {
                self.error = "Couldn’t save the Lightroom options. " + error.localizedDescription
                return
            }
        }
        finish(next)
    }

    @ViewBuilder private var general: some View {
        Section {
            Toggle("Open Move & Copy at login", isOn: $login)
            if SMAppService.mainApp.status == .requiresApproval {
                Button("Approve in Login Items…") { SMAppService.openSystemSettingsLoginItems() }
            }
            Toggle("Scan connected drives when the app opens", isOn: $draft.scanAtLaunch)
            Toggle("Scan new drives when connected", isOn: $draft.scanOnConnect)
        } header: {
            Text("Startup")
        } footer: {
            Text(
                "With automatic scanning off, choose Scan from the menu bar. Every transfer waits for your approval."
            )
        }
        Section("Media") {
            Picker("Default selection", selection: $draft.media) {
                Text("Photos").tag(Mode.photos)
                Text("Videos").tag(Mode.videos)
                Text("Both").tag(Mode.both)
            }.pickerStyle(.segmented)
            Picker("Scan location", selection: $draft.cameraOnly) {
                Text("Entire drive").tag(false)
                Text("DCIM and PRIVATE only").tag(true)
            }
        }
        Section("After a successful transfer") {
            Toggle("Eject camera cards after a full import", isOn: $draft.ejectCamera)
            Text(
                "Only for camera cards with no skipped files. Partial imports and external drives stay mounted."
            ).font(.caption).foregroundStyle(.secondary)
            Toggle("Play a sound", isOn: $draft.sound)
            Toggle("Show receipt in Finder", isOn: $draft.showReceipt)
        }
    }

    private func field(_ title: String, _ placeholder: String, _ value: Binding<String>) -> some View {
        LabeledContent(title) {
            TextField(title, text: value, prompt: Text(placeholder)).labelsHidden()
                .textFieldStyle(.roundedBorder).frame(maxWidth: 323)
        }
    }

    @ViewBuilder private var server: some View {
        Section {
            field("SSH host", "Alias or user@host", $draft.host)
            field("Port", "Use SSH configuration", $draft.port)
            field("Library path", Preferences().library, $draft.library)
        } header: {
            Text("Connection")
        } footer: {
            Text(
                "Use the absolute path on the server. Accept its host key in Terminal and set up SSH key access first."
            )
        }
        Section {
            HStack {
                Button("Test Connection") { test() }.disabled(testing)
                if testing { ProgressView().controlSize(.small) }
                if !testResult.isEmpty {
                    Label(
                        testResult,
                        systemImage: passed ? "checkmark.circle.fill" : "exclamationmark.circle.fill"
                    )
                    .foregroundStyle(passed ? Color.green : Color.orange).font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                }
            }
            Text("Checks the current host and folders without saving changes or writing files.").font(
                .callout
            ).foregroundStyle(.secondary)
        }
        Section("Photo sorting") {
            Text(
                "Photos need a sorter on your server, such as FTP Camera Dropbox. Videos go directly into dated folders."
            )
            Link(
                "Set up FTP Camera Dropbox ↗",
                destination: URL(string: "https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart")!)
        }
    }

    private func test() {
        let p = draft.normalized
        if let message = p.problem {
            error = message
            return
        }
        error = ""
        testing = true
        testResult = ""
        DispatchQueue.global(qos: .utility).async {
            let result = Agent.request(["health"], prefs: p)
            DispatchQueue.main.async {
                testing = false
                guard p.route == draft.normalized.route else { return }
                passed = result?.flag("reachable") == true
                testResult =
                    passed
                    ? "Connected to \(p.serverName). Both folders are accessible."
                    : (result?["message"] as? String
                        ?? "Check SSH access to \(p.serverName) and the library path.")
            }
        }
    }

    @ViewBuilder private var folders: some View {
        Section {
            field("Photo inbox", "incoming", $draft.inbox)
            field("Sorted library", "sorted", $draft.sorted)
            field("Video folder", "video", $draft.clips)
            Button("Restore Folder Names") {
                draft.inbox = "incoming"
                draft.sorted = "sorted"
                draft.clips = "video"
            }
        } header: {
            Text("Folder names")
        } footer: {
            Text(
                "Match the inbox and sorted folder to your server. Changes here leave the sorter, Lightroom and existing files untouched."
            )
        }
        Section("Destination preview") {
            let p = draft.normalized
            preview(
                "Photos via the sorter", "photo",
                [p.library + "/" + p.inbox + "/", "→ " + p.sorted + "/YYYY-MM-DD/{raw,jpg,heif}/"])
            preview(
                "Videos and camera files", "video",
                [p.library + "/" + p.sorted + "/YYYY-MM-DD/" + p.clips + "/"])
        }
    }
    private func preview(_ title: String, _ icon: String, _ lines: [String]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title, systemImage: icon).fontWeight(.medium)
            Text(lines.joined(separator: "\n")).font(.system(.callout, design: .monospaced))
                .foregroundStyle(.secondary).textSelection(.enabled).fixedSize(
                    horizontal: false, vertical: true)
        }.padding(.vertical, 3)
    }

    @ViewBuilder private var transfers: some View {
        Section {
            Toggle("Copy only", isOn: $draft.copyOnly)
            Toggle("Default action is Move", isOn: $draft.defaultMove).disabled(draft.copyOnly)
            Toggle("Ask again before Move", isOn: $draft.confirmMove).disabled(draft.copyOnly)
            Toggle("Re-read originals before deleting on Move", isOn: $draft.recheckMove).disabled(
                draft.copyOnly)
            Toggle("Fast Move for already-uploaded videos (FTP)", isOn: $draft.fastVideoMove).disabled(
                draft.copyOnly)
            Toggle("Write portable import manifest on cards", isOn: $draft.cardManifest)
            Stepper(
                "Wait for photo sorting up to \(draft.sortMinutes) min", value: $draft.sortMinutes,
                in: 1...120)
        } header: {
            Text("Originals")
        } footer: {
            Text(
                "Copy only hides Move. Move removes selected originals after server SHA-256 verification. Turning off re-read skips the second full card read; Fast Move and portable manifests use sampled card checks paired with server SHA-256. A sorter timeout keeps originals in place."
            )
        }
        Section("Progress") {
            Picker("Speed units", selection: $draft.binary) {
                Text("MB/s").tag(false)
                Text("MiB/s").tag(true)
            }.pickerStyle(.segmented)
            Toggle("Show speed graph", isOn: $draft.graph)
            Toggle("Show time remaining", isOn: $draft.eta)
        }
        Section {
            Button("Show Receipts in Finder") {
                let url = Self.support.appendingPathComponent("Move & Copy/Receipts")
                do {
                    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
                    NSWorkspace.shared.open(url)
                } catch { self.error = error.localizedDescription }
            }
        }
    }

    private func refresh() {
        guard !refreshing else { return }
        refreshing = true
        DispatchQueue.global(qos: .utility).async {
            let connected = ExternalDrive.connected()
            DispatchQueue.main.async {
                drives = connected
                refreshing = false
            }
        }
    }

    @ViewBuilder private var driveSettings: some View {
        Section {
            ForEach(drives) { drive in
                Toggle(
                    "Ignore " + drive.name,
                    isOn: Binding(
                        get: { !draft.excluded.isDisjoint(with: drive.related) },
                        set: { drive.setIgnored($0, in: &draft) }
                    )
                ).disabled(drive.block.isEmpty).help(drive.id)
            }
            if drives.isEmpty && !refreshing {
                Text("No external media connected.").foregroundStyle(.secondary)
            }
            HStack {
                Button("Refresh Drives") { refresh() }.disabled(refreshing)
                if refreshing { ProgressView().controlSize(.small) }
            }
        } header: {
            Text("Connected storage")
        } footer: {
            Text(
                "Ignored drives stay excluded when renamed. Internal disks, network shares and disk images are always skipped."
            )
        }
        let offline = draft.excluded.subtracting(drives.flatMap { $0.related })
        Section("Other exclusions") {
            ForEach(offline.sorted(), id: \.self) { id in
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(draft.driveNames[id] ?? "Saved drive")
                        Text(id).font(.system(.caption, design: .monospaced)).foregroundStyle(.secondary)
                            .textSelection(.enabled)
                    }
                    Spacer()
                    Button("Stop Ignoring") {
                        draft.excluded.remove(id)
                        draft.driveNames.removeValue(forKey: id)
                    }
                }
            }
            HStack {
                TextField("Volume or partition UUID", text: $newID).textFieldStyle(.roundedBorder)
                Button("Add") {
                    guard let id = UUID(uuidString: newID.trimmingCharacters(in: .whitespacesAndNewlines))
                    else {
                        error = "Enter a valid volume or partition UUID."
                        return
                    }
                    draft.excluded.insert(id.uuidString)
                    newID = ""
                }.disabled(newID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
    }

    @ViewBuilder private var lightroom: some View {
        if LibraryLink.matches(draft.normalized) {
            Section {
                Toggle("Prepare new photos in Lightroom Classic", isOn: $draft.prepare)
                Picker("Preview size", selection: $presets.width) {
                    Text("1,440 px").tag(1440)
                    Text("2,560 px").tag(2560)
                    Text("3,840 px").tag(3840)
                }
                Toggle("Notify me when photos are ready", isOn: $draft.notifyReady)
            } header: {
                Text("After import")
            } footer: {
                Text(
                    "Lightroom requests JPEG previews at this size. Turn preparation off to skip new photos copied by this app. Wireless imports keep their own settings."
                )
            }
            if LibraryLink.supportsHistory {
                Section {
                    Toggle("Repair missing previews and retry failed TIFFs", isOn: $draft.repairLibrary)
                    Toggle("Check for replaced files", isOn: $draft.checkReplacements)
                    Toggle("Telegram when a decision is needed", isOn: $draft.telegramDecisions)
                } header: {
                    Text("Library checks")
                } footer: {
                    Text("While Move & Copy runs, it checks every five minutes and can reconnect the share. Replacement checks build a SHA-256 index in the background. Changes are flagged for review. Alerts use your upload bot.")
                }
            }
            Section {
                ForEach(presets.cameras.keys.sorted(), id: \.self) { key in
                    LabeledContent(presets.cameras[key] ?? key) {
                        CameraPresetPicker(
                            names: presets.names,
                            choice: Binding(
                                get: { presets.choices[key] ?? "" }, set: { presets.choices[key] = $0 }))
                    }
                }
            } header: {
                Text("Camera presets")
            } footer: {
                Text(
                    "For new RAW files without saved edits. Open Lightroom Classic to refresh the list of installed presets."
                )
            }
        } else {
            Section {
                Text("Current library isn’t linked to FTPDropbox. Configure the matching server and library path to enable Lightroom preview and preset options.")
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        Section("FTPDropbox plug-in") {
            LabeledContent(
                "Automatic imports",
                value: [
                    "paused": "Paused", "manual": "While Lightroom is open",
                    "auto": "Including background launches",
                ][pluginMode] ?? "Check Lightroom")
            Text(
                "To pause all imports or change background launches, open Lightroom Classic and choose Library → Plug-in Extras → FTPDropbox Settings."
            )
            if let url = NSWorkspace.shared.urlForApplication(
                withBundleIdentifier: "com.adobe.LightroomClassicCC7")
            {
                Button("Open Lightroom Classic") {
                    NSWorkspace.shared.openApplication(at: url, configuration: .init())
                }
            }
        }.onAppear {
            DispatchQueue.global(qos: .utility).async {
                let file = Self.support.appendingPathComponent("Move & Copy/Lightroom/mode")
                let mode = (try? String(contentsOf: file, encoding: .utf8))?.trimmingCharacters(
                    in: .whitespacesAndNewlines) ?? ""
                DispatchQueue.main.async { pluginMode = mode }
            }
        }
        Section("XMP") {
            Text("Lightroom Classic manages automatic XMP writes in Catalog Settings → Metadata.")
        }
    }
}

enum LoginItem {
    static var active: Bool {
        let status = SMAppService.mainApp.status
        return status == .enabled || status == .requiresApproval
    }
    static func set(_ enabled: Bool) throws {
        if enabled {
            try SMAppService.mainApp.register()
        } else {
            try SMAppService.mainApp.unregister()
        }
        if SMAppService.mainApp.status == .requiresApproval {
            SMAppService.openSystemSettingsLoginItems()
        }
    }
}
