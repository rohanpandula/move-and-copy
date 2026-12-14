import AppKit
import SwiftUI

struct Panel: View {
    @ObservedObject var m: Agent
    @State var expanded = false
    func quantity(_ n: Int, _ noun: String) -> String {
        String(n) + " " + noun + (n == 1 ? "" : "s")
    }
    @State var held = false
    func icon(_ symbol: String, _ hint: String, _ f: @escaping () -> Void) -> some View {
        Button(action: f) {
            Image(systemName: symbol).font(.system(size: 15, weight: .medium)).foregroundStyle(muted).frame(
                width: 29, height: 29
            ).background(.black.opacity(0.055), in: Circle())
        }.buttonStyle(.plain).help(hint).accessibilityLabel(hint)
    }
    func glyph(_ symbol: String, _ c: Color = blue) -> some View {
        Image(systemName: symbol).font(.system(size: 15, weight: .medium)).foregroundStyle(c).frame(width: 20)
    }
    func heading(_ t: String, _ r: String = "") -> some View {
        HStack {
            Text(t).fontWeight(.semibold)
            Spacer()
            Text(r).note()
        }
    }
    var gear: some View { icon("gearshape", "Settings") { m.settings = true } }
    var hero: some View {
        HStack(spacing: 13) {
            CardArt(size: 44)
            VStack(alignment: .leading, spacing: 2) {
                Text(m.title).font(.system(size: 18, weight: .semibold)).lineLimit(1).truncationMode(.middle)
                if m.title.lowercased() != m.volume.str("name").lowercased() {
                    Text(m.volume.str("name")).note().lineLimit(1)
                }
                Text(quantity(m.pics.count, "photo") + " · " + quantity(m.movies.count, "video")).note()
            }
            Spacer()
            gear
            icon("arrow.clockwise", "Scan again") { m.scan(m.volume) }
        }
    }
    var idle: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 13) {
                CardArt(size: 44)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Move & Copy").font(.system(size: 18, weight: .semibold))
                    Text(m.online.isEmpty ? "FTPDropbox on Unraid" : m.online).note()
                }
                Spacer()
                gear
                icon("xmark", "Hide") { m.onHide() }
            }
            if m.devices.isEmpty {
                Text(
                    "Connect a camera, card or external drive. You’ll choose what to transfer before anything is copied or removed."
                ).note()
            } else {
                ForEach(m.devices.keys.sorted(), id: \.self) { k in
                    Button {
                        if let v = m.devices[k] { m.review(v) }
                    } label: {
                        HStack {
                            glyph("externaldrive")
                            Text(m.devices[k]?.str("name") ?? k)
                            Spacer()
                            Text(m.reviews[k] == nil ? "Scan" : "Review").foregroundStyle(blue)
                        }
                        .frame(height: 30).contentShape(Rectangle())
                    }.buttonStyle(.plain).insetBox()
                }
            }
            Divider()
            HStack {
                Button("Receipts") { revealReceipts() }
                Button("Check server") { m.health() }
                Spacer()
                Button("Quit Move & Copy") { NSApp.terminate(nil) }
            }.buttonStyle(.plain).foregroundStyle(muted).font(.system(size: 12))
        }
    }
    func revealReceipts() {
        let fm = FileManager.default
        if !m.receipt.isEmpty && fm.fileExists(atPath: m.receipt) {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: m.receipt)])
        } else {
            let u = fm.homeDirectoryForCurrentUser.appendingPathComponent(
                "Library/Application Support/Move & Copy/Receipts")
            try? fm.createDirectory(at: u, withIntermediateDirectories: true)
            NSWorkspace.shared.open(u)
        }
    }
    func paths(_ video: Bool, _ template: Bool = false) -> some View {
        let groups = video ? m.movies : m.pics
        let paths = Set(groups.map { "sorted/" + $0.str("day") + "/" + $0.str("category") + "/" }).sorted()
        return HStack(alignment: .top, spacing: 9) {
            glyph(video ? "video.fill" : "photo.fill", video ? .indigo : blue)
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text(video ? "Videos" : "Photos").fontWeight(.medium)
                    Spacer()
                    Text(video ? "By recording date" : "Via sorter").note()
                }
                if !video { Text("FTPDropbox/incoming/").font(.system(size: 12, design: .monospaced)) }
                if template {
                    Text(
                        video ? "FTPDropbox/sorted/YYYY-MM-DD/video/" : "↳ sorted/YYYY-MM-DD/{raw,jpg,heif}/"
                    ).font(.system(size: 12, design: .monospaced))
                } else {
                    ForEach(paths.prefix(3), id: \.self) { p in
                        Text((video ? "FTPDropbox/" : "↳ ") + p).font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(video ? ink : muted)
                    }
                    if paths.count > 3 { Text("+ \(paths.count-3) more folders in the file list").note() }
                }
            }
        }.padding(.vertical, 7)
    }
    var destinations: some View {
        VStack(alignment: .leading, spacing: 0) {
            if m.selected.photosOn && !m.pics.isEmpty {
                paths(false)
                if m.pics.allSatisfy({ $0.files.first?.flag("exists") == true }) {
                    Text("Photos verified on Unraid in this session.").note().padding(.bottom, 5)
                }
            }
            if m.selected == .both && !m.pics.isEmpty && !m.movies.isEmpty { Divider() }
            if m.selected.videosOn && !m.movies.isEmpty {
                paths(true)
                if !m.doc.str("videoError").isEmpty {
                    Text(m.doc.str("videoError")).foregroundStyle(.orange).font(.system(size: 12)).padding(
                        .bottom, 5)
                } else {
                    let existing = m.movies.filter { $0.files.first?.flag("exists") == true }.count
                    let extras = m.movies.reduce(0) { $0 + max(0, $1.files.count - 1) }
                    heading(
                        quantity(m.movies.count - existing, "new video") + " · " + String(existing)
                            + " already on Unraid")
                    let missing = m.movies.filter { $0.files.first?.flag("exists") == true }.flatMap {
                        $0.files.dropFirst()
                    }.filter { !$0.flag("exists") }.count
                    Text(
                        extras > 0
                            ? quantity(extras, "camera file") + " included."
                                + (missing > 0
                                    ? " Adding " + String(missing) + " missing from existing clips." : "")
                            : "Embedded metadata stays with each clip. No separate camera files matched."
                    ).note().padding(.vertical, 5)
                }
            }
            Divider()
            Button {
                expanded.toggle()
            } label: {
                HStack {
                    Text(expanded ? "Hide files" : "Show files")
                    Spacer()
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                }.foregroundStyle(blue).frame(height: 29).contentShape(Rectangle())
            }.buttonStyle(.plain)
            if expanded {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        ForEach(Array(m.chosen.enumerated()), id: \.offset) { _, g in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(g.files.first?.str("rel") ?? "").font(
                                    .system(size: 12, weight: .semibold)
                                ).textSelection(.enabled)
                                Text("→ sorted/" + g.str("day") + "/" + g.str("category") + "/").note()
                                if g.str("kind") == "video" {
                                    ForEach(Array(g.files.enumerated()), id: \.offset) { i, f in
                                        Text(
                                            (i == 0 ? "Clip" : (f.str("rel") as NSString).lastPathComponent)
                                                + (f.flag("exists") ? " · Already on Unraid" : " · To copy")
                                        ).note()
                                    }
                                }
                            }
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }.frame(height: 125)
            }
        }.insetBox()
    }
    var choose: some View {
        VStack(alignment: .leading, spacing: 12) {
            hero
            if !m.groups.isEmpty {
                Selection(value: $m.selected)
                heading("Destinations on Unraid", amount(m.bytes) + " selected")
                if m.chosen.isEmpty { Text("No files in this selection.").note() } else { destinations }
            } else {
                Text("No eligible photos or videos found.").note()
            }
            if let excluded = m.doc["held"] as? [String], !excluded.isEmpty {
                Button(held ? "Hide skipped files" : "\(excluded.count) skipped for review") { held.toggle() }
                    .buttonStyle(.plain).foregroundStyle(blue)
                if held {
                    ScrollView { Text(excluded.joined(separator: "\n")).note().textSelection(.enabled) }
                        .frame(height: 72)
                }
            }
            if m.available {
                VStack(alignment: .leading, spacing: 3) {
                    Text("**Copy** keeps originals on this device.")
                    if m.volume.flag("writable") {
                        Text(
                            "**Move** removes all selected originals after verification, including those already on Unraid."
                        )
                    } else {
                        Text("Read-only device. Move is unavailable.")
                    }
                }.note()
            }
            if !m.pending.isEmpty { Text("\(m.pending.count) more connected volumes waiting.").note() }
            HStack(spacing: 8) {
                Button(m.groups.isEmpty ? "Done" : "Not Now") { m.reset() }.buttonStyle(ButtonLook())
                if m.available {
                    Button("Copy") { m.begin(false) }.buttonStyle(ButtonLook())
                    if m.volume.flag("writable") {
                        Button("Move") { m.begin(true) }.buttonStyle(ButtonLook(primary: true))
                    }
                } else if !m.chosen.isEmpty && !m.doc.str("videoError").isEmpty {
                    Button("Retry video check") { m.retryVideos() }.buttonStyle(ButtonLook(primary: true))
                } else if let mode = m.otherMedia {
                    Button(mode == .photos ? "Show photos" : "Show videos") { m.selected = mode }
                        .buttonStyle(ButtonLook(primary: true))
                }
            }
        }
    }
    var settings: some View {
        VStack(alignment: .leading, spacing: 13) {
            HStack {
                glyph("gearshape.fill")
                Text("Move & Copy Settings").font(.system(size: 17, weight: .semibold))
                Spacer()
                icon("xmark", "Close settings") { m.dismissSettings(save: false) }
            }
            VStack(alignment: .leading, spacing: 7) {
                heading("Server", "SSH key required")
                TextField("SSH alias or user@host", text: $m.host)
                TextField("Absolute FTPDropbox path", text: $m.library)
                Text("Exclude drives by volume UUID (optional)").note()
                TextField("Comma-separated UUIDs", text: $m.excluded)
                Text("FTPDropbox is the server folder where FTP Camera Dropbox sorts your photos.").note()
                Link("Set up FTP Camera Dropbox ↗", destination: URL(string: "https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart")!)
                    .font(.system(size: 12, weight: .medium)).foregroundStyle(blue)
                if !Agent.dependencies {
                    Text("The media helper is unavailable. Reinstall Move & Copy.").note()
                }
                if !m.setupError.isEmpty {Text(m.setupError).foregroundStyle(.red).font(.caption)}
            }.textFieldStyle(.roundedBorder)
            heading("Default selection", "Ask on every connection")
            Selection(value: $m.preferred)
            heading("FTPDropbox on Unraid")
            VStack(spacing: 2) {
                paths(false, true)
                Divider()
                paths(true, true)
            }.insetBox()
            VStack(spacing: 0) {
                ToggleRow(text: "Show speed graph", on: $m.graph)
                Divider()
                ToggleRow(text: "Show time remaining", on: $m.time)
            }.insetBox()
            heading("Always excluded")
            HStack {
                glyph("externaldrive.fill", muted)
                Text("Internal drives")
                Spacer()
                glyph("network", muted)
                Text("Network drives")
            }.frame(height: 28).insetBox()
            HStack {
                glyph("checkmark.shield.fill", green)
                Text("Verify every file with SHA-256 before removing originals.").note()
                Spacer()
                Button("Save") { m.dismissSettings(save: true) }.buttonStyle(ButtonLook(primary: true)).frame(width: 78)
            }
        }
    }
    var running: some View {
        let row = m.status
        let phase = row.str("phase")
        let percent = min(1, max(0, row.num("fraction")))
        let speed = row.num("speed")
        let eta = Int(row.num("eta"))
        return VStack(alignment: .leading, spacing: 15) {
            HStack(spacing: 12) {
                CardArt(size: 42)
                VStack(alignment: .leading, spacing: 3) {
                    Text(phase).font(.system(size: 16, weight: .semibold))
                    Text(
                        m.volume.str("name")
                            + (m.screen == .transfer ? (m.moving ? " · Move" : " · Copy") : "")
                    ).note()
                }
                Spacer()
                icon("minus", "Hide") { m.onHide() }
            }
            if phase == "Copying" || phase == "Rechecking originals" {
                HStack(alignment: .firstTextBaseline) {
                    Text(speed > 0 ? String(format: "%.1f", speed / 1e6) : "—").font(
                        .system(size: 26, weight: .semibold)
                    ).monospacedDigit()
                    Text("MB/s").foregroundStyle(muted)
                    Spacer()
                    if m.time && eta > 0 {
                        Text(String(format: "%d:%02d left in this step", eta / 60, eta % 60)).note()
                            .monospacedDigit()
                    }
                }
                if m.graph && phase == "Copying" && m.progress.count > 1 {
                    let samples = m.progress
                    Canvas { ctx, size in
                        let peak = samples.max() ?? 1
                        var line = Path()
                        for (i, n) in samples.enumerated() {
                            let pt = CGPoint(
                                x: Double(i) * size.width / Double(samples.count - 1),
                                y: size.height * (1 - 0.94 * n / peak))
                            if i == 0 { line.move(to: pt) } else { line.addLine(to: pt) }
                        }
                        ctx.stroke(line, with: .color(blue), lineWidth: 1.5)
                        line.addLine(to: CGPoint(x: size.width, y: size.height))
                        line.addLine(to: CGPoint(x: 0, y: size.height))
                        line.closeSubpath()
                        ctx.fill(line, with: .color(blue.opacity(0.1)))
                    }.frame(height: 46)
                }
            }
            if row["fraction"] != nil {
                ProgressView(value: percent).progressViewStyle(.linear)
                heading(
                    row.num("total") > 0 ? amount(row.num("bytes")) + " of " + amount(row.num("total")) : "",
                    String(format: "%.0f%%", percent * 100))
            } else {
                ProgressView().controlSize(.small)
            }
            if !row.str("file").isEmpty {
                Text(row.str("file")).lineLimit(2).truncationMode(.middle).fontWeight(.medium)
            }
            if !row.str("path").isEmpty {
                Text("FTPDropbox/" + row.str("path")).font(.system(size: 12, design: .monospaced))
            }
            if m.committing {
                Text("All files verified. Keep the device connected until cleanup finishes.").note()
            } else {
                if m.screen == .transfer {
                    Text(
                        m.moving
                            ? "Originals stay until all selected files and metadata are verified."
                            : "All originals stay on this device."
                    ).note()
                }
                Button(m.screen == .scan ? "Not Now" : "Stop & Keep Originals") {
                    m.cancel()
                    m.reset()
                }.buttonStyle(ButtonLook())
            }
        }
    }
    var finish: some View {
        let ok = m.screen == .done
        let r = m.result
        return VStack(alignment: .leading, spacing: 14) {
            HStack {
                glyph(ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill", ok ? green : .orange)
                Text(ok ? (m.moving ? "Move complete" : "Copy complete") : "Transfer stopped").font(
                    .system(size: 17, weight: .semibold))
                Spacer()
            }
            if ok {
                Text(quantity(Int(r.num("count")), "file") + " verified on Unraid").fontWeight(.medium)
                Text(
                    "\(Int(r.num("new"))) copied · \(Int(r.num("existing"))) already there · "
                        + quantity(Int(r.num("removed")), "original") + " removed"
                ).note()
                if let folders = r["folders"] as? [String] {
                    ScrollView {
                        Text(folders.map { "FTPDropbox/" + $0 + "/" }.joined(separator: "\n")).font(
                            .system(size: 12, design: .monospaced)
                        ).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                    }.frame(height: min(130, CGFloat(folders.count) * 21)).insetBox()
                }
                if m.reviews[m.volume.str("path")] != nil && !m.groups.isEmpty {
                    let other = m.otherMedia
                    let label = other == .photos ? "Review photos" : other == .videos ? "Review videos" : "Review files"
                    Button { m.review(m.volume, choice: other) } label: {
                        HStack {
                            Text(label).fontWeight(.medium)
                            Spacer()
                            if other == .photos { Text(quantity(m.pics.count, "photo")).note() }
                            if other == .videos { Text(quantity(m.movies.count, "video")).note() }
                            Image(systemName: "chevron.right")
                        }.foregroundStyle(blue).contentShape(Rectangle())
                    }.buttonStyle(.plain).insetBox()
                }
            } else {
                Text(m.detail).note().textSelection(.enabled)
            }
            HStack {
                if !m.receipt.isEmpty { Button("Receipt") { revealReceipts() }.buttonStyle(ButtonLook()) }
                if !ok && m.devices[m.volume.str("path")] != nil {
                    Button("Rescan") { m.scan(m.volume) }.buttonStyle(ButtonLook())
                }
                Button(m.pending.isEmpty ? "Done" : "Next device") { m.reset() }.buttonStyle(
                    ButtonLook(primary: true))
            }
        }
    }
    var body: some View {
        Group {
            if m.settings {
                settings
            } else {
                switch m.screen {
                case .idle: idle
                case .scan, .transfer: running
                case .choose: choose
                case .done, .error: finish
                }
            }
        }.font(.system(size: 13)).foregroundStyle(ink).padding(19).frame(width: 426).background(
            Color(white: 0.973)
        )
        .environment(\.colorScheme, .light).onChange(of: m.screen) {
            expanded = false
            held = false
        }
    }
}
