import AppKit
import SwiftUI
import UniformTypeIdentifiers

// The watcher handles only explicit exports in a dedicated local folder.
// It never launches Lightroom, opens an original or contacts another computer.
final class LaptopPackages: ObservableObject {
    static let shared = LaptopPackages()
    private let fm = FileManager.default
    let base: URL
    var exports: URL { base.appendingPathComponent("Exports", isDirectory: true) }
    var output: URL { base.appendingPathComponent("Packages", isDirectory: true) }
    @Published var source: URL?
    @Published var info: J = [:]
    @Published var progress = ""
    @Published var problem = ""
    @Published var finished: URL?
    @Published var watchStatus = ""
    private var timer: Timer?
    private var previous = [URL: String]()
    // Do not reopen every old export every 30 seconds. A new catalog file
    // invalidates the in-memory shortcut. Stored tokens also survive relaunches.
    private var processed = [URL: Date]()
    private var failedTokens = Set<String>()
    private var scanning = false
    private let store: UserDefaults
    private var enabled: Bool { timer != nil }
    private var generation = UUID()
    var busy: Bool { !progress.isEmpty }

    init(root: URL? = nil, store: UserDefaults = .standard) {
        self.store = store
        base =
            root
            ?? FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Pictures/Move & Copy", isDirectory: true)
    }

    func configure(_ watch: Bool) {
        guard watch != enabled else { return }
        timer?.invalidate()
        timer = nil
        generation = UUID()
        previous.removeAll()
        failedTokens.removeAll()
        watchStatus = ""
        if watch {
            timer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in self?.poll()
            }
            timer?.tolerance = 5
            poll()
        }
    }

    func ensure(_ folder: URL) throws {
        for url in [base, folder] {
            try fm.createDirectory(at: url, withIntermediateDirectories: true)
            let values = try url.resourceValues(forKeys: [.isSymbolicLinkKey, .volumeIsLocalKey])
            if values.isSymbolicLink == true || values.volumeIsLocal != true {
                throw CocoaError(.fileWriteNoPermission)
            }
        }
    }

    func reveal(_ folder: URL) {
        do {
            try ensure(folder)
            NSWorkspace.shared.open(folder)
        } catch { problem = "Couldn’t open " + folder.path + ". " + error.localizedDescription }
    }

    func select() {
        let panel = NSOpenPanel()
        panel.title = "Choose an exported Lightroom catalog"
        panel.prompt = "Check Export"
        panel.message = "Choose the .lrcat file inside the exported shoot folder."
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        if let type = UTType(filenameExtension: "lrcat") { panel.allowedContentTypes = [type] }
        if fm.fileExists(atPath: exports.path) { panel.directoryURL = exports }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        inspect(url)
    }

    func inspect(_ url: URL) {
        guard !busy else { return }
        source = url
        info = [:]
        problem = ""
        finished = nil
        progress = "Checking previews…"
        DispatchQueue.global(qos: .utility).async {
            let result = Self.request(url)
            DispatchQueue.main.async {
                self.progress = ""
                self.info = result
                self.problem = result.str("message")
            }
        }
    }

    private static func request(_ file: URL, _ args: [String] = []) -> J {
        Agent.request(["catalog", file.path] + args, prefs: Preferences())
            ?? ["message": "The catalog check stopped. Check the export and try again."]
    }

    func create(_ url: URL, token: String, automatic: Bool = false) {
        guard !busy, !token.isEmpty else { return }
        do { try ensure(output) } catch {
            problem = "Couldn’t open the Packages folder. " + error.localizedDescription
            return
        }
        progress = "Creating and verifying \(url.deletingPathExtension().lastPathComponent).zip…"
        problem = ""
        finished = nil
        let destination = output.path
        DispatchQueue.global(qos: .utility).async {
            let result = Self.request(url, [destination, token])
            DispatchQueue.main.async {
                self.progress = ""
                self.problem = result.str("message")
                if !result.str("path").isEmpty {
                    self.failedTokens.remove(token)
                    self.finished = URL(fileURLWithPath: result.str("path"))
                    if url.deletingLastPathComponent().deletingLastPathComponent().standardizedFileURL
                        == self.exports.standardizedFileURL
                    {
                        self.store.set(true, forKey: "packaged." + token)
                    }
                    if self.source == url {
                        self.source = nil
                        self.info = [:]
                    }
                    if automatic { self.watchStatus = "" }
                } else if automatic {
                    self.failedTokens.insert(token)
                }
            }
        }
    }

    func poll() {
        guard enabled, !scanning, !busy else { return }
        scanning = true
        let id = generation
        let known = previous
        let done = processed
        let failed = failedTokens
        DispatchQueue.global(qos: .utility).async {
            var observed = [URL: String]()
            var completed = [URL: Date]()
            var next: (URL, String)?
            var status = ""
            do {
                try self.ensure(self.exports)
                let folders = try self.fm.contentsOfDirectory(
                    at: self.exports, includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey],
                    options: [.skipsHiddenFiles])
                for folder in folders.sorted(by: { $0.path < $1.path }) {
                    let v = try folder.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
                    guard v.isDirectory == true, v.isSymbolicLink != true else { continue }
                    let name = folder.lastPathComponent
                    let catalog = folder.appendingPathComponent(name + ".lrcat")
                    guard self.fm.fileExists(atPath: catalog.path) else { continue }
                    let date = try catalog.resourceValues(forKeys: [.contentModificationDateKey])
                        .contentModificationDate
                    if let date, done[catalog] == date {
                        completed[catalog] = date
                        continue
                    }
                    let zip = self.output.appendingPathComponent(name + ".zip")
                    let result = Self.request(catalog)
                    let token = result.str("token")
                    if token.isEmpty {
                        status = name + " · " + result.str("message")
                        continue
                    }
                    if self.store.bool(forKey: "packaged." + token) {
                        completed[catalog] = date
                        continue
                    }
                    if failed.contains(token) {
                        status = name + " · Packaging failed. Fix or re-export to retry."
                        continue
                    }
                    if self.fm.fileExists(atPath: zip.path) {
                        status = name + ".zip already exists. Move it before retrying."
                        continue
                    }
                    observed[catalog] = token
                    if known[catalog] == token, next == nil { next = (catalog, token) }
                }
            } catch { status = error.localizedDescription }
            let snapshot = observed
            let skipped = completed
            let candidate = next
            let message = status.isEmpty && !observed.isEmpty ? "Waiting for a stable export…" : status
            DispatchQueue.main.async {
                self.scanning = false
                guard self.generation == id, self.enabled else { return }
                self.previous = snapshot
                self.processed = skipped
                self.watchStatus = message
                if let (file, token) = candidate, !self.busy {
                    self.create(file, token: token, automatic: true)
                }
            }
        }
    }
}

struct LaptopPane: View {
    @Binding var automatic: Bool
    var readOnly = false
    @ObservedObject var jobs = LaptopPackages.shared

    var body: some View {
        Section {
            Text(
                "In Lightroom Classic, select a shoot and choose File → Export as Catalog. Check Include available previews. Uncheck Export negative files."
            )
            .fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("Choose Exported Catalog…") { jobs.select() }.disabled(jobs.busy)
                Spacer()
                if LibraryLink.appURL != nil { Button("Open Lightroom Classic") { LibraryLink.open() } }
            }
            if let file = jobs.source {
                VStack(alignment: .leading, spacing: 5) {
                    Label(file.lastPathComponent, systemImage: "photo.stack").fontWeight(.medium)
                        .lineLimit(1).truncationMode(.middle)
                    if !jobs.info.str("token").isEmpty {
                        Text(
                            "\(Int(jobs.info.num("photos"))) photos · \(amount(jobs.info.num("size"))) · \(Int(jobs.info.num("smart"))) Smart Previews"
                        )
                        Text(
                            "Each photo has a preview of at least \(Int(jobs.info.num("minimum"))) px on its long edge. Originals stay in place."
                        ).note()
                        Button("Create ZIP") { jobs.create(file, token: jobs.info.str("token")) }
                            .buttonStyle(.borderedProminent).disabled(jobs.busy)
                    }
                }
            }
            if jobs.busy {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(jobs.progress)
                }
            }
            if !jobs.problem.isEmpty {
                Label(jobs.problem, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
                if let url = jobs.source {
                    Button("Check Again") { jobs.inspect(url) }.disabled(jobs.busy)
                }
            }
            if let file = jobs.finished {
                HStack {
                    Label {
                        Text((jobs.source != nil ? "Last packaged · " : "Verified · ") + file.lastPathComponent)
                            .lineLimit(1).truncationMode(.middle)
                    } icon: {
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                    }
                    Spacer()
                    Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([file]) }
                }
            }
            Button("Show Packages") { jobs.reveal(jobs.output) }
        } header: {
            Text("Prepare for Laptop")
        } footer: {
            Text(
                "ZIPs stay in ~/Pictures/Move & Copy/Packages with edits and any exported Smart Previews. Nothing is sent to another computer."
            )
        }
        Section {
            Toggle("Automatically package Lightroom exports", isOn: $automatic).disabled(readOnly)
            if automatic {
                Button("Show Exports Folder") { jobs.reveal(jobs.exports) }
                if !jobs.watchStatus.isEmpty { Text(jobs.watchStatus).note() }
            }
        } footer: {
            Text(
                "When enabled, export each shoot to ~/Pictures/Move & Copy/Exports with a unique name. Keep Move & Copy running until the ZIP is verified."
            )
        }
        Section("On the laptop") {
            Text(
                "Unzip locally and open the .lrcat beside its previews. Lightroom may rebuild previews. Include Smart Previews to edit offline."
            )
            .fixedSize(horizontal: false, vertical: true)
        }
    }
}
