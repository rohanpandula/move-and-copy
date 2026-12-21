import AppKit
import SwiftUI

struct Panel: View {
    @ObservedObject var m: Agent
    @State var expanded = false
    @State var reviewing = false
    @State var details = false
    func quantity(_ n: Int, _ noun: String) -> String {
        String(n) + " " + noun + (n == 1 ? "" : "s")
    }
    @State var held = false
    @State var confirm = false
    func icon(_ symbol: String, _ hint: String, _ f: @escaping () -> Void) -> some View {
        Button(action: f) {
            Image(systemName: symbol).font(.system(size: 15, weight: .medium)).foregroundStyle(muted)
                .frame(
                    width: 29, height: 29
                ).background(Color.primary.opacity(0.07), in: Circle())
        }.buttonStyle(.plain).help(hint).accessibilityLabel(hint)
    }
    func glyph(_ symbol: String, _ c: Color = blue) -> some View {
        Image(systemName: symbol).font(.system(size: 15, weight: .medium)).foregroundStyle(c).frame(
            width: 20)
    }
    func heading(_ t: String, _ r: String = "") -> some View {
        HStack {
            Text(t).fontWeight(.semibold)
            Spacer()
            Text(r).note()
        }
    }
    var gear: some View { icon("gearshape", "Settings") { m.onSettings() } }
    var hero: some View {
        HStack(spacing: 13) {
            CardArt(size: 44)
            VStack(alignment: .leading, spacing: 2) {
                Text(m.title).font(.system(size: 18, weight: .semibold)).lineLimit(1).truncationMode(
                    .middle)

                Text(
                    quantity(m.pics.count, "photo") + " · " + quantity(m.movies.count, "video") + " · "
                        + amount(m.allBytes)
                ).note()
            }
            Spacer()
            gear
            if reviewing || m.groups.isEmpty {
                icon("arrow.clockwise", "Scan again") { m.scan(m.volume) }
            }
        }
    }
    var idle: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 13) {
                CardArt(size: 44)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Move & Copy").font(.system(size: 18, weight: .semibold))
                    Text(m.connectionStatus).note()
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
                Button("Recent Imports") { m.open(.history) }
                Button("Library Health") { m.open(.health) }
                Menu("More") {
                    Button("Prepare for Laptop…") { m.open(.laptop) }
                    Divider()
                    Button("Refresh drives") { m.discover() }
                    Button("Check server") { m.health() }
                    Button("Show receipts in Finder") { revealReceipts() }
                }.menuStyle(.borderlessButton).fixedSize()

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
    func paths(_ video: Bool) -> some View {
        let groups = video ? m.movies : m.pics
        let paths = Set(
            groups.map { folder($0) + "/" }
        ).sorted()
        return HStack(alignment: .top, spacing: 9) {
            glyph(video ? "video.fill" : "photo.fill", video ? .indigo : blue)
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text(video ? "Videos" : "Photos").fontWeight(.medium)
                    Spacer()
                    Text(video ? "By recording date" : "Via sorter").note()
                }
                if !video {
                    Text(m.prefs.libraryName + "/" + m.prefs.inbox + "/").font(
                        .system(size: 12, design: .monospaced))
                }
                ForEach(paths.prefix(3), id: \.self) { p in
                    Text((video ? m.prefs.libraryName + "/" : "↳ ") + p).font(
                        .system(size: 12, design: .monospaced)
                    )
                    .foregroundStyle(video ? ink : muted)
                }
                if paths.count > 3 { Text("+ \(paths.count-3) more folders in the file list").note() }
            }
        }.padding(.vertical, 7)
    }
    var destinations: some View {
        VStack(alignment: .leading, spacing: 0) {
            if m.selected.photosOn && !m.pics.isEmpty {
                paths(false)
                if m.pics.allSatisfy({ $0.files.first?.flag("exists") == true }) {
                    Text("Photos matched on \(m.prefs.serverName).").note().padding(.bottom, 5)
                } else if m.doc.str("photoError").isEmpty {
                    let existing = m.pics.filter { $0.files.first?.flag("exists") == true }.count
                    Text("\(m.pics.count-existing) new · \(existing) already on \(m.prefs.serverName)").note()
                        .padding(.bottom, 5)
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
                            + " already on \(m.prefs.serverName)")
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
                                Text(
                                    "→ " + folder(g) + "/"
                                )
                                .note()
                                if g.str("kind") == "photo", let f = g.files.first {
                                    Text(
                                        f.flag("exists")
                                            ? "Matched · " + f.str("dest") : "Via " + m.prefs.inbox + "/"
                                    ).note()
                                }
                                if g.str("kind") == "video" {
                                    ForEach(Array(g.files.enumerated()), id: \.offset) { i, f in
                                        Text(
                                            (i == 0 ? "Clip" : (f.str("rel") as NSString).lastPathComponent)
                                                + (f.flag("exists")
                                                    ? " · Already on \(m.prefs.serverName)" : " · To copy")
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
    func folder(_ group: J) -> String {
        if let f = group.files.first, f.flag("exists"), !f.str("dest").isEmpty {
            return (f.str("dest") as NSString).deletingLastPathComponent
        }
        return m.prefs.sorted + "/" + group.str("day") + "/" + group.str("category")
    }
    var film: some View {
        HStack(spacing: 4) {
            ForEach(0..<min(5, m.groups.count), id: \.self) { i in
                let video = m.groups[i].str("kind") == "video"
                ZStack {
                    Color.primary.opacity(0.065)
                    if i < m.thumbnails.count, let pic = m.thumbnails[i] {
                        GeometryReader { g in
                            Image(nsImage: pic).resizable().scaledToFill().frame(
                                width: g.size.width, height: g.size.height)
                        }
                    } else {
                        glyph(video ? "video.fill" : "photo.fill", muted)
                    }
                    if i == 4 && m.groups.count > 5 {
                        Color.black.opacity(0.48)
                        Text("+\(m.groups.count-5)").foregroundStyle(.white).bold()
                    }
                }.overlay(alignment: .bottomTrailing) {
                    if video && !(i == 4 && m.groups.count > 5) {
                        Image(systemName: "video.fill").font(.system(size: 10)).foregroundStyle(.white)
                            .padding(4).background(.black.opacity(0.48), in: Capsule()).padding(4)
                    }
                }.frame(maxWidth: 75).frame(height: 54).clipShape(RoundedRectangle(cornerRadius: 8))
            }
        }.accessibilityLabel("Media previews")
    }
    func pathSummary(_ folders: [String], label: String) -> some View {
        let days = Set(
            folders.compactMap { $0.split(separator: "/").dropFirst().first.map(String.init) })
        let summary = days.count == 1 ? days.first! : "\(days.count) dates"
        return VStack(alignment: .leading, spacing: 6) {
            Text(label).font(.system(size: 12, weight: .semibold))
            HStack(spacing: 6) {
                glyph("folder.fill", .cyan)
                Text(
                    [m.prefs.serverName, m.prefs.libraryName, m.prefs.sorted, summary].joined(
                        separator: "  ›  ")
                ).note().textSelection(.enabled)
            }
        }
    }
    @ViewBuilder var importAction: some View {
        let count = m.copyCount
        let canMove = !m.prefs.copyOnly && m.volume.flag("writable")
        let label =
            count == 0
            ? "Verify \(m.chosen.count) " + (m.chosen.count == 1 ? "Item" : "Items")
            : "Copy \(count) " + (count == 1 ? "Item" : "Items")
        HStack(spacing: 0) {
            Button {
                m.begin(false)
            } label: {
                Text(label).fontWeight(.semibold).frame(maxWidth: .infinity).frame(height: 34).contentShape(
                    Rectangle())
            }.buttonStyle(.plain)
            if canMove {
                Rectangle().fill(.white.opacity(0.4)).frame(width: 1, height: 18)
                Menu {
                    Button("Copy · Keep originals") { m.begin(false) }
                    Divider()
                    Button(
                        "Move · Remove all \(m.chosen.count) selected items after verification",
                        role: .destructive
                    ) {
                        if m.prefs.confirmMove { confirm = true } else { m.begin(true) }
                    }
                } label: {
                    Image(systemName: "chevron.down").font(.system(size: 12, weight: .bold)).frame(
                        width: 36, height: 34
                    ).contentShape(Rectangle())
                }.menuStyle(.borderlessButton).menuIndicator(.hidden).frame(width: 37).padding(.trailing, 3)
                    .help("Copy or Move").accessibilityLabel("Copy or Move")
            }
        }.foregroundStyle(.white).background(blue, in: Capsule())
            .alert("Move selected files?", isPresented: $confirm) {
                Button("Cancel", role: .cancel) {}
                Button("Move", role: .destructive) { m.begin(true) }
            } message: {
                Text(
                    "Move removes all selected originals, including duplicates and matched camera files, after verification on \(m.prefs.serverName)."
                )
            }
    }
    var choose: some View {
        VStack(alignment: .leading, spacing: 13) {
            hero
            if !m.groups.isEmpty {
                if !reviewing {
                    film
                    Selection(value: $m.selected)
                }
                if m.chosen.isEmpty {
                    Text("No files in this selection.").note()
                } else {
                    let unknown =
                        (m.selected.photosOn && !m.doc.str("photoError").isEmpty)
                        || (m.selected.videosOn && !m.doc.str("videoError").isEmpty)
                    HStack(spacing: 4) {
                        if unknown {
                            Text("Matches unavailable").foregroundStyle(.orange)
                        } else {
                            Text("\(m.copyCount) to copy").fontWeight(.semibold)
                            Text("· \(m.chosen.count-m.copyCount) on \(m.prefs.serverName)").note()
                        }
                        Spacer()
                        Button {
                            reviewing.toggle()
                        } label: {
                            Text(reviewing ? "‹ Back" : "Review ›")
                        }.buttonStyle(.plain).foregroundStyle(Color.accentColor)
                    }
                    Divider()
                    if reviewing {
                        heading("Destinations", unknown ? "Check required" : amount(m.newBytes) + " to copy")
                        Text(m.prefs.library).note().textSelection(.enabled)
                        destinations
                    } else {
                        pathSummary(m.chosen.map { folder($0) }, label: "Final folder")
                        if m.selected.photosOn && !m.pics.isEmpty && m.linked {
                            Divider()
                            HStack(spacing: 9) {
                                if let url = LibraryLink.appURL {
                                    Image(nsImage: NSWorkspace.shared.icon(forFile: url.path)).resizable()
                                        .frame(
                                            width: 30, height: 30)
                                }
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Prepare in Lightroom Classic")
                                    Text(
                                        LibraryLink.active
                                            ? (m.prepare
                                                ? "\(PresetOptions.load().width) px previews"
                                                : "Skip newly copied photos")
                                            : "Paused in Lightroom"
                                    ).note()
                                }
                                Spacer()
                                Toggle("Prepare in Lightroom Classic", isOn: $m.prepare).labelsHidden()
                                    .toggleStyle(
                                        .switch
                                    ).disabled(!LibraryLink.active)
                            }
                        }
                    }
                    if unknown {
                        Text(
                            m.selected.videosOn && !m.doc.str("videoError").isEmpty
                                ? m.doc.str("videoError") : m.doc.str("photoError")
                        ).note()
                    }
                }
            } else {
                Text("No eligible photos or videos found.").note()
            }
            if let excluded = m.doc["held"] as? [String], !excluded.isEmpty {
                Button(held ? "Hide skipped files" : "\(excluded.count) skipped for review") {
                    held.toggle()
                }.buttonStyle(.plain).foregroundStyle(.orange)
                if held {
                    ScrollView { Text(excluded.joined(separator: "\n")).note().textSelection(.enabled) }
                        .frame(height: 72)
                }
            }
            if !m.pending.isEmpty { Text("\(m.pending.count) more connected volumes waiting.").note() }
            if m.available {
                Text(
                    "Copy keeps your originals."
                        + (m.prefs.copyOnly || !m.volume.flag("writable")
                            ? " Copy only."
                            : " Move removes all selected originals after verification, including matches.")
                ).note()
                if m.wholeCard && m.canEject && m.prefs.ejectCamera {
                    Text("This card will eject after verification.").note()
                }
            }
            HStack(spacing: 9) {
                Button(m.groups.isEmpty ? "Done" : "Not Now") { m.reset() }.buttonStyle(ButtonLook()).frame(
                    width: 112)
                if m.available {
                    importAction
                } else if !m.chosen.isEmpty {
                    Button("Retry checks") { m.retryChecks() }.buttonStyle(ButtonLook(primary: true))
                } else if let mode = m.otherMedia {
                    Button(mode == .photos ? "Show photos" : "Show videos") { m.selected = mode }.buttonStyle(
                        ButtonLook(primary: true))
                }
            }
        }
    }
    var running: some View {
        let row = m.status
        let phase = row.str("phase")
        let percent = min(1, max(0, row.num("fraction")))
        let speed =
            phase == "Copying" && row.num("speed") == 0 ? (m.progress.last ?? 0) : row.num("speed")
        let eta = Int(row.num("eta"))
        return VStack(alignment: .leading, spacing: 15) {
            HStack(spacing: 12) {
                CardArt(size: 42)
                VStack(alignment: .leading, spacing: 3) {
                    Text(phase == "Copying" ? "Copying to \(m.prefs.serverName)" : phase)
                        .font(.system(size: 16, weight: .semibold))
                    Text(
                        m.volume.str("name")
                            + (m.screen == .transfer ? (m.moving ? " · Move" : " · Copy") : "")
                    ).note()
                }
                Spacer()
                if phase == "Copying" || phase == "Paused" {
                    icon(
                        m.pauseRequested ? "play.fill" : "pause.fill",
                        m.pauseRequested ? "Resume" : "Pause after this file"
                    ) { m.togglePause() }
                } else if m.screen == .scan {
                    icon("minus", "Hide") { m.onHide() }
                }
            }
            if m.pauseRequested && phase == "Copying" { Text("Pausing after this file…").note() }
            if phase == "Copying" || phase == "Rechecking originals" {
                VStack(spacing: 6) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(
                            speed > 0
                                ? String(format: "%.1f", speed / (m.prefs.binary ? 1_048_576 : 1e6)) : "—"
                        )
                        .font(
                            .system(size: 26, weight: .semibold)
                        ).monospacedDigit()
                        Text(m.prefs.binary ? "MiB/s" : "MB/s").foregroundStyle(muted)
                        Spacer()
                        if m.prefs.eta && eta > 0 {
                            Text(String(format: "%d:%02d left in this step", eta / 60, eta % 60)).note()
                                .monospacedDigit()
                        }
                    }
                    if m.prefs.graph && phase == "Copying" && m.progress.count > 1 {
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
                }.padding(11).background(
                    Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 13))
            }
            if row["fraction"] != nil {
                ProgressView(value: percent).progressViewStyle(.linear)
                heading(
                    row.num("total") > 0 ? amount(row.num("bytes")) + " of " + amount(row.num("total")) : "",
                    String(format: "%.0f%%", percent * 100))
            } else {
                ProgressView().controlSize(.small)
            }
            if m.screen == .transfer {
                HStack {
                    glyph("checkmark.shield", muted)
                    Text("Verified on " + m.prefs.serverName)
                    Spacer()
                    Text(
                        m.committing || phase == "Rechecking originals"
                            ? "Complete"
                            : row["verified"] != nil
                                ? "\(Int(row.num("verified"))) of \(Int(row.num("count")))" : "Waiting"
                    ).note()
                }
                if m.linked {
                    HStack {
                        glyph("externaldrive", muted)
                        Text("Backup")
                        Spacer()
                        Text("Check after transfer").note()
                    }
                    if m.awaiting {
                        HStack {
                            glyph("camera.aperture", muted)
                            Text("Lightroom previews")
                            Spacer()
                            Text("After sorting").note()
                        }
                    }
                }
                Divider()
                HStack {
                    Button(details ? "Hide Details" : "Show Details") { details.toggle() }.buttonStyle(.plain)
                        .foregroundStyle(Color.accentColor)
                    Spacer()
                    Button("Hide") { m.onHide() }
                }
            }
            if (details || m.screen == .scan) && !row.str("file").isEmpty {
                Text(row.str("file")).lineLimit(2).truncationMode(.middle).fontWeight(.medium)
            }
            if details && !row.str("path").isEmpty {
                Text(m.prefs.libraryName + "/" + row.str("path")).font(
                    .system(size: 12, design: .monospaced))
            }
            if m.committing {
                Text("All files verified. Keep the device connected until cleanup finishes.").note()
            } else {
                if m.screen == .transfer && !details {
                    Text("Keep your camera or drive connected.").note()
                } else if m.screen == .transfer {
                    Text(
                        m.moving
                            ? "Originals stay until all selected files and metadata are verified."
                            : "All originals stay on this device."
                    ).note()
                }
                if m.screen == .scan || details || phase == "Paused" {
                    Button(m.screen == .scan ? "Not Now" : "Stop & Keep Originals") {
                        m.cancel()
                        m.reset()
                    }.buttonStyle(ButtonLook())
                }
            }
        }
    }
    var finish: some View {
        let ok = m.screen == .done
        let r = m.result
        let title =
            m.ejecting
            ? "Ejecting…"
            : m.ready
                ? "Ready to edit"
                : m.ejected ? "Safe to disconnect" : m.moving ? "Move complete" : "Copy complete"
        return VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Image(systemName: ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill").font(
                    .system(size: 31)
                ).foregroundStyle(ok ? green : .orange)
                VStack(alignment: .leading, spacing: 3) {
                    Text(ok ? title : "Transfer stopped").font(.system(size: 19, weight: .semibold))
                    Text(m.title).note()
                }
                Spacer()
                if !m.ejecting { gear }
            }
            if ok {
                if m.ejected {
                    Text(
                        m.ready
                            ? "Card ejected. Safe to disconnect."
                            : m.moving
                                ? "Card ejected after cleanup." : "Card ejected. Originals kept on the card."
                    ).note()
                } else if !m.ejectError.isEmpty {
                    Text(m.ejectError).foregroundStyle(.orange)
                } else if m.devices[m.volume.str("path")] != nil && !m.ejecting {
                    Text("Still mounted. Eject before disconnecting.").note()
                }
                if m.ready && !m.moving && m.wholeCard && !m.thumbnails.isEmpty && !m.groups.isEmpty {
                    film
                }
                heading("Verified on \(m.prefs.serverName)", quantity(Int(r.num("count")), "file"))
                Text(
                    "\(Int(r.num("new"))) copied · \(Int(r.num("existing"))) already there · \(Int(r.num("removed"))) originals removed"
                ).note()
                if m.linked {
                    let checked = Int(m.backup.num("verified"))
                    let total = Int(m.backup.num("count"))
                    heading(
                        "Backup",
                        total > 0
                            ? "\(checked) of \(total) verified"
                            : m.backup.isEmpty ? "Checking…" : "Unavailable")
                    if m.backup.num("mismatched") > 0 {
                        Text("A backup checksum differs. Keep the originals and review the receipt.")
                            .foregroundStyle(.orange)
                    } else if total > checked {
                        Text("Waiting for the scheduled backup. Recheck in Library Health.").note()
                    }
                }
                if r.num("videos") > 0 {
                    heading("Videos saved", quantity(Int(r.num("videos")), "clip"))
                }
                if m.awaiting {
                    Divider()
                    let total = (r["photos"] as? [String])?.count ?? 0
                    let ready = Int(m.preview.num("ready"))
                    heading("Lightroom Classic", "\(ready) of \(total) previews")
                    if !m.ready {
                        ProgressView(value: Double(ready), total: Double(max(1, total)))
                        Text(
                            LibraryLink.mode == "paused"
                                ? "Imports are paused in Lightroom."
                                : m.preview.num("blocked") > 0
                                    ? "Some matching files are outside the automatic import queue. Review them in Lightroom."
                                    : m.preview["error"] != nil
                                        ? "Couldn’t check previews. Check the share and catalog."
                                        : LibraryLink.mode == "manual"
                                            ? "Open Lightroom Classic to finish importing."
                                            : "Waiting for import and preview confirmation."
                        ).note()
                    }
                }
                if let folders = r["folders"] as? [String] {
                    pathSummary(folders, label: "Saved to")
                    DisclosureGroup("Show folders") {
                        ForEach(folders, id: \.self) { folder in
                            Text(folder + "/").note().textSelection(.enabled)
                        }
                    }.font(.callout)
                }
                if m.ready { Button("Prepare for Laptop…") { m.open(.laptop) } }
                if m.canEject { Button("Eject card") { m.eject() } }
                if !m.ejecting && !m.ejected && m.reviews[m.volume.str("path")] != nil && !m.groups.isEmpty {
                    let other = m.otherMedia
                    let label =
                        other == .photos
                        ? "Review photos" : other == .videos ? "Review videos" : "Review files"
                    Button {
                        m.review(m.volume, choice: other)
                    } label: {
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
                if ok && m.awaiting && LibraryLink.appURL != nil {
                    Button("Open Lightroom") { LibraryLink.open() }.buttonStyle(ButtonLook(primary: m.ready))
                        .frame(width: 153)
                }
                Button(m.pending.isEmpty ? "Done" : "Next") { m.reset() }.buttonStyle(
                    ButtonLook(primary: !m.ready))
            }.disabled(m.ejecting)
        }
    }
    var body: some View {
        Group {
            switch m.screen {
            case .idle: idle
            case .scan, .transfer: running
            case .choose: choose
            case .done, .error: finish
            }
        }.font(.system(size: 13)).foregroundStyle(ink).padding(19).frame(width: 426).background(
            Color(nsColor: .windowBackgroundColor)
        )
        .onChange(of: m.screen) {
            reviewing = false
            details = false
            expanded = false
            held = false
        }
    }
}
