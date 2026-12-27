import AppKit
import SwiftUI

struct Panel: View {
    @ObservedObject var m: Agent
    @State var expanded = false
    @State var details = false
    func quantity(_ n: Int, _ noun: String) -> String {
        String(n) + " " + noun + (n == 1 ? "" : "s")
    }
    @State var held = false
    @State var fileFilter = 0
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
                    m.groups.isEmpty
                        ? (m.slotCount(m.volume) > 1 ? "\(m.slotCount(m.volume)) cards" : "Ready")
                        : (quantity(m.pics.count, "photo") + " · " + quantity(m.movies.count, "video")
                            + (m.allBytes > 0 ? " · " + amount(m.allBytes) : "")
                            + (m.slotCount(m.volume) > 1 ? " · \(m.slotCount(m.volume)) cards" : ""))
                ).note()
            }
            Spacer()
            gear
            if m.reviewing {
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
                    if let v = m.devices[k] {
                        HStack(spacing: 8) {
                            Button {
                                m.review(v)
                            } label: {
                                HStack {
                                    glyph(
                                        !v.str("camera").isEmpty
                                            ? "camera.fill" : (v.flag("card") ? "sdcard" : "externaldrive"))
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(m.deviceTitle(v)).lineLimit(1).truncationMode(.middle)
                                        if let cap = m.capacities[k], !cap.isEmpty {
                                            Text(
                                                cap
                                                    + (v.flag("card") && v.str("camera").isEmpty
                                                        ? " · Card" : "")
                                            ).font(.system(size: 11))
                                                .foregroundStyle(muted)
                                        }
                                    }
                                    Spacer()
                                    Text(m.reviews[k] == nil ? "Scan" : "Review").foregroundStyle(linkBlue)
                                }
                                .frame(minHeight: 32).contentShape(Rectangle())
                            }.buttonStyle(.plain)
                            if v.flag("card") {
                                if m.ejectingDevices.contains(k) {
                                    ProgressView().controlSize(.small).frame(width: 24, height: 24)
                                } else {
                                    Button {
                                        m.ejectDevice(v)
                                    } label: {
                                        Image(systemName: "eject.fill").font(.system(size: 11)).foregroundStyle(muted)
                                            .frame(width: 24, height: 24)
                                            .background(Color.primary.opacity(0.06), in: Circle())
                                    }.buttonStyle(.plain).help("Eject \(m.deviceTitle(v))")
                                        .accessibilityLabel("Eject \(m.deviceTitle(v))")
                                }
                            } else {
                                Color.clear.frame(width: 24, height: 24)
                            }
                        }.insetBox()
                    }
                }
            }
            if !m.idleNotice.isEmpty {
                Label(m.idleNotice, systemImage: "exclamationmark.triangle")
                    .font(.system(size: 12)).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Divider()
            HStack {
                Button("Recent Imports") { m.openHistory(.history) }
                if m.linked {
                    Button("Library Health") { m.openHistory(.health) }
                }
                Menu("More") {
                    Button("Refresh Drives") { m.discover() }
                    Button("Check Server") { m.health() }
                    Button("Show Receipts in Finder") { revealReceipts() }
                }.menuStyle(.borderlessButton).fixedSize().opacity(0.62)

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
            let u = LibraryLink.base.appendingPathComponent("Receipts")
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
                    let missing = m.movies.filter { $0.files.first?.flag("exists") == true }.flatMap {
                        $0.files.dropFirst()
                    }.filter { !$0.flag("exists") }.count
                    Text(
                        quantity(m.movies.count - existing, "new video") + " · " + String(existing)
                            + " already on \(m.prefs.serverName)"
                            + (extras > 0
                                ? " · " + quantity(extras, "camera file")
                                    + (missing > 0 ? " (\(missing) missing)" : "")
                                : "")
                    ).note().padding(.bottom, 5)
                }
            }
            Divider()
            Button {
                expanded.toggle()
            } label: {
                HStack {
                    Text(expanded ? "Hide Files" : "Show Files")
                    Spacer()
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                }.foregroundStyle(linkBlue).frame(height: 29).contentShape(Rectangle())
            }.buttonStyle(.plain)
            if expanded {
                let filtered = m.chosen.filter { g in
                    let hasNew = g.files.contains { !$0.flag("exists") }
                    if fileFilter == 1 { return hasNew }
                    if fileFilter == 2 { return !hasNew }
                    return true
                }
                Picker("Filter", selection: $fileFilter) {
                    Text("All (\(m.chosen.count))").tag(0)
                    Text("New (\(m.copyCount))").tag(1)
                    Text("On server (\(m.chosen.count - m.copyCount))").tag(2)
                }.pickerStyle(.segmented).labelsHidden().controlSize(.small).padding(.bottom, 6)
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        ForEach(Array(filtered.enumerated()), id: \.offset) { _, g in
                            let groupBytes = g.files.reduce(0.0) {
                                $0 + (($1["sig"] as? [NSNumber])?[2].doubleValue ?? 0)
                            }
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(g.files.first?.str("rel") ?? "").font(
                                        .system(size: 12, weight: .semibold)
                                    ).lineLimit(1).truncationMode(.middle).textSelection(.enabled)
                                    Spacer()
                                    if groupBytes > 0 {
                                        Text(amount(groupBytes)).font(.system(size: 11, design: .monospaced))
                                            .foregroundStyle(muted)
                                    }
                                    if let f = g.files.first, let url = m.fileURL(for: f) {
                                        Button {
                                            NSWorkspace.shared.activateFileViewerSelecting([url])
                                        } label: {
                                            Image(systemName: "magnifyingglass").font(.system(size: 10))
                                                .foregroundStyle(muted)
                                        }.buttonStyle(.plain).help("Reveal in Finder")
                                            .accessibilityLabel("Reveal in Finder")
                                    }
                                }
                                if g.str("kind") == "photo", let f = g.files.first {
                                    if f.flag("exists") {
                                        Text("Matched · " + f.str("dest")).note()
                                    } else {
                                        Text("→ " + folder(g) + "/ · Via " + m.prefs.inbox + "/").note()
                                    }
                                } else {
                                    Text("→ " + folder(g) + "/").note()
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
                }.frame(height: 165)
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
                let overflow = i == 4 && m.groups.count > 5
                let hasThumb = i < m.thumbnails.count && m.thumbnails[i] != nil
                ZStack {
                    Color.primary.opacity(0.065)
                    if i < m.thumbnails.count, let pic = m.thumbnails[i] {
                        GeometryReader { g in
                            Image(nsImage: pic).resizable().scaledToFill().frame(
                                width: g.size.width, height: g.size.height)
                        }
                    } else if !overflow {
                        glyph(video ? "video.fill" : "photo.fill", muted)
                    }
                    if overflow {
                        Color.black.opacity(0.48)
                        Text("+\(m.groups.count - (hasThumb ? 5 : 4))").foregroundStyle(.white).bold()
                    }
                }.overlay(alignment: .bottomTrailing) {
                    if video && !overflow {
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
        let totalFiles = m.chosen.reduce(0) { $0 + $1.files.count }
        let canMove = !m.prefs.copyOnly && m.volume.flag("writable")
        let primaryMove = canMove && m.prefs.defaultMove
        let scopeSuffix = totalFiles > m.chosen.count ? " (\(totalFiles) files)" : ""
        let label =
            primaryMove
            ? (count == 0
                ? "Verify & Remove \(m.chosen.count) " + (m.chosen.count == 1 ? "Item" : "Items")
                : "Move \(m.chosen.count) " + (m.chosen.count == 1 ? "Item" : "Items"))
            : (count == 0
                ? "Check \(m.chosen.count) " + (m.chosen.count == 1 ? "Item" : "Items")
                : "Copy \(count) " + (count == 1 ? "Item" : "Items"))
        HStack(spacing: 0) {
            Button {
                if primaryMove {
                    if m.prefs.confirmMove { m.confirmMovePrompt = true } else { m.begin(true) }
                } else {
                    m.begin(false)
                }
            } label: {
                Text(label).fontWeight(.semibold).frame(maxWidth: .infinity).frame(height: 32).contentShape(
                    Rectangle())
            }.buttonStyle(.plain)
            if canMove {
                Rectangle().fill(.white.opacity(0.4)).frame(width: 1, height: 18)
                Menu {
                    if primaryMove {
                        Button(
                            "Move · Remove all \(m.chosen.count) selected items\(scopeSuffix) after verification",
                            role: .destructive
                        ) {
                            if m.prefs.confirmMove { m.confirmMovePrompt = true } else { m.begin(true) }
                        }
                        Divider()
                        Button("Copy · Keep originals") { m.begin(false) }
                    } else {
                        Button("Copy · Keep originals") { m.begin(false) }
                        Divider()
                        Button(
                            "Move · Remove all \(m.chosen.count) selected items\(scopeSuffix) after verification",
                            role: .destructive
                        ) {
                            if m.prefs.confirmMove { m.confirmMovePrompt = true } else { m.begin(true) }
                        }
                    }
                } label: {
                    Image(systemName: "chevron.down").font(.system(size: 12, weight: .bold)).frame(
                        width: 36, height: 32
                    ).contentShape(Rectangle())
                }.menuStyle(.borderlessButton).menuIndicator(.hidden).frame(width: 37).padding(.trailing, 3)
                    .help("Copy or Move").accessibilityLabel("Copy or Move")
            }
        }.foregroundStyle(.white).background(blue, in: Capsule())
            .alert("Move selected files?", isPresented: $m.confirmMovePrompt) {
                Button("Cancel", role: .cancel) {}
                Button("Move", role: .destructive) { m.begin(true) }
            } message: {
                Text(
                    "Move removes all \(m.chosen.count) selected items\(scopeSuffix), including duplicates and matched camera files, after verification on \(m.prefs.serverName)."
                )
            }
    }
    var choose: some View {
        VStack(alignment: .leading, spacing: 13) {
            hero
            if !m.groups.isEmpty {
                if !m.reviewing {
                    film
                    if !m.pics.isEmpty && !m.movies.isEmpty {
                        Selection(value: $m.selected)
                    }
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
                            m.reviewing.toggle()
                        } label: {
                            Text(m.reviewing ? "‹ Back" : "View Files ›")
                        }.buttonStyle(.plain).foregroundStyle(Color.accentColor)
                    }
                    Divider()
                    if m.reviewing {
                        heading("Destinations", unknown ? "Check required" : amount(m.newBytes) + " to copy")
                        Text(m.prefs.library).note().textSelection(.enabled)
                        destinations
                    } else {
                        pathSummary(m.chosen.map { folder($0) }, label: unknown ? "Planned folder" : "Destination")
                        if m.selected.photosOn && !m.pics.isEmpty && m.linked {
                            Divider()
                            HStack(spacing: 9) {
                                if let icon = Agent.lightroomIcon {
                                    Image(nsImage: icon).resizable()
                                        .frame(
                                            width: 30, height: 30)
                                }
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Prepare in Lightroom Classic")
                                    Text(
                                        m.lightroomActive
                                            ? (m.prepare
                                                ? "\(m.previewWidth) px previews"
                                                : "Skip newly copied photos")
                                            : "Paused in Lightroom"
                                    ).note()
                                }
                                Spacer()
                                Toggle("Prepare in Lightroom Classic", isOn: $m.prepare).labelsHidden()
                                    .toggleStyle(
                                        .switch
                                    ).disabled(!m.lightroomActive)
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
                Button(held ? "Hide Skipped Files" : "\(excluded.count) \(excluded.count == 1 ? "File" : "Files") Will Stay on Card") {
                    held.toggle()
                }.buttonStyle(.plain).foregroundStyle(.orange)
                if held {
                    ScrollView {
                        Text(excluded.joined(separator: "\n")).note().textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: min(96, CGFloat(excluded.count) * 18 + 6))
                }
            }
            if !m.pending.isEmpty {
                Text(quantity(m.pending.count, "more device") + " waiting.").note()
            }
            if !m.chosen.isEmpty && m.outOfServerSpace && !m.reviewing {
                Label(
                    "Needs \(amount(m.newBytes)) — only \(amount(m.serverFreeBytes)) free on \(m.prefs.serverName).",
                    systemImage: "exclamationmark.triangle.fill"
                ).font(.system(size: 12)).foregroundStyle(.red)
            }
            if m.available && !m.reviewing {
                if m.lowServerSpace {
                    Label(
                        "Low space on \(m.prefs.serverName): about \(amount(max(0, m.serverFreeBytes - m.newBytes))) will remain after copying.",
                        systemImage: "exclamationmark.triangle"
                    ).font(.system(size: 12)).foregroundStyle(.orange)
                }
                if m.hasFutureDate {
                    Label(
                        "Some capture dates are in the future — check your camera clock.",
                        systemImage: "clock.badge.exclamationmark"
                    ).font(.system(size: 12)).foregroundStyle(.orange)
                }
                let canMove = !m.prefs.copyOnly && m.volume.flag("writable")
                let primaryMove = canMove && m.prefs.defaultMove
                if m.copyCount == 0 && !m.chosen.isEmpty {
                    Label(
                        primaryMove
                            ? "All selected items appear to be on \(m.prefs.serverName) — Move verifies and removes them."
                            : "All selected items appear to be on \(m.prefs.serverName) — Check verifies matches.",
                        systemImage: "checkmark.seal.fill"
                    ).font(.system(size: 12)).foregroundStyle(green)
                }
                Text(
                    primaryMove
                        ? "Move removes all selected originals after verification, including matches. Use the menu for Copy."
                        : !canMove
                            ? "All originals will stay on this device."
                            : "Copy keeps your originals. Move removes all selected originals after verification."
                ).note()
                if m.wholeCard && m.canEject && m.prefs.ejectCamera {
                    Text(
                        (m.slotCount(m.volume) > 1 ? "This camera" : "This card")
                            + " will eject after verification."
                    ).note()
                }
            }
            HStack(spacing: 9) {
                if m.groups.isEmpty {
                    Button("Scan Again") { m.scan(m.volume) }.buttonStyle(ButtonLook())
                    Button("Done") { m.reset() }.buttonStyle(ButtonLook(primary: true))
                } else if m.reviewing {
                    Button("‹ Back to Summary") { m.reviewing = false }.buttonStyle(ButtonLook(primary: true))
                } else {
                    Button("Review Later") { m.reset() }.buttonStyle(ButtonLook()).frame(width: 118)
                    if m.outOfServerSpace && !m.chosen.isEmpty {
                        Button("Check Space Again") { m.health() }.buttonStyle(ButtonLook(primary: true))
                    } else if m.available {
                        importAction
                    } else if !m.chosen.isEmpty {
                        Button("Retry Checks") { m.retryChecks() }.buttonStyle(ButtonLook(primary: true))
                    } else if let mode = m.otherMedia {
                        Button(mode == .photos ? "Show Photos" : "Show Videos") { m.selected = mode }
                            .buttonStyle(ButtonLook(primary: true))
                    }
                }
            }
        }
    }
    func pipelineStepIndex(_ phase: String) -> Int {
        if phase.hasPrefix("Copying") || phase == "Paused" || phase.hasPrefix("Checking") { return 0 }
        if phase.hasPrefix("Waiting for photo sorting") { return 1 }
        if phase.hasPrefix("Verifying") || phase == "Rechecking originals" { return 2 }
        if phase.hasPrefix("Removing") { return 3 }
        return 0
    }
    func amountPair(_ done: Double, _ total: Double) -> String {
        let gb: Double = m.prefs.binary ? 1_073_741_824 : 1e9
        let mb: Double = m.prefs.binary ? 1_048_576 : 1e6
        if total >= gb {
            return String(format: "%.2f of %.2f %@", done / gb, total / gb, m.prefs.binary ? "GiB" : "GB")
        }
        if total >= mb {
            return String(format: "%.1f of %.1f %@", done / mb, total / mb, m.prefs.binary ? "MiB" : "MB")
        }
        return amount(done) + " of " + amount(total)
    }
    @ViewBuilder func pipelineBar(_ phase: String) -> some View {
        let showSort = m.selected.photosOn && !m.pics.isEmpty
        let steps: [(Int, String)] =
            [(0, "Copy")] + (showSort ? [(1, "Sort")] : []) + [(2, "Verify")]
            + (m.moving ? [(3, "Remove")] : [])
        let current = pipelineStepIndex(phase)
        HStack(spacing: 6) {
            ForEach(Array(steps.enumerated()), id: \.offset) { idx, item in
                let done = item.0 < current
                let active = item.0 == current
                HStack(spacing: 4) {
                    Image(
                        systemName: done
                            ? "checkmark.circle.fill" : active ? "circle.inset.filled" : "circle"
                    ).font(.system(size: 10))
                        .foregroundStyle(done ? green : active ? blue : muted.opacity(0.6))
                    Text(item.1).font(.system(size: 11, weight: active ? .semibold : .regular))
                        .foregroundStyle(done ? green : active ? ink : muted)
                }
                .lineLimit(1)
                .fixedSize(horizontal: true, vertical: false)
                if idx < steps.count - 1 {
                    Rectangle().fill(done ? green.opacity(0.5) : Color.primary.opacity(0.12))
                        .frame(minWidth: 8, maxWidth: .infinity)
                        .frame(height: 1)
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
        let unitDiv: Double = m.prefs.binary ? 1_048_576 : 1e6
        let unitLabel = m.prefs.binary ? "MiB/s" : "MB/s"
        return VStack(alignment: .leading, spacing: 15) {
            HStack(spacing: 12) {
                CardArt(size: 42)
                VStack(alignment: .leading, spacing: 3) {
                    Text(phase == "Copying" ? "Copying to \(m.prefs.serverName)" : phase)
                        .font(.system(size: 16, weight: .semibold))
                    HStack(spacing: 6) {
                        Text(m.title).note()
                        if m.screen == .transfer {
                            if m.moving {
                                Text("Move")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(.orange)
                                    .padding(.horizontal, 6).padding(.vertical, 1.5)
                                    .background(Color.orange.opacity(0.16), in: Capsule())
                            } else {
                                Text("Copy")
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(muted)
                                    .padding(.horizontal, 6).padding(.vertical, 1.5)
                                    .background(Color.primary.opacity(0.08), in: Capsule())
                            }
                        }
                    }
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
            if m.screen == .transfer { pipelineBar(phase) }
            if m.pauseRequested && phase == "Copying" { Text("Pausing after this file…").note() }
            if phase == "Copying" || phase == "Rechecking originals" {
                VStack(spacing: 6) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(
                            speed > 0
                                ? String(format: "%.1f", speed / unitDiv) : "—"
                        )
                        .font(
                            .system(size: 26, weight: .semibold)
                        ).monospacedDigit()
                        Text(unitLabel).foregroundStyle(muted)
                        Spacer()
                        if m.prefs.eta && eta > 0 {
                            Text(
                                phase == "Copying"
                                    ? String(format: "~%d:%02d copy left", eta / 60, eta % 60)
                                    : String(format: "~%d:%02d left", eta / 60, eta % 60)
                            ).note()
                                .monospacedDigit()
                        }
                    }
                    if m.prefs.graph && phase == "Copying" && m.progress.count > 1 {
                        let samples = m.progress
                        let sorted = samples.sorted()
                        let peak = sorted.last ?? 1
                        let avg = samples.reduce(0, +) / Double(samples.count)
                        let p90 = sorted[Int(Double(sorted.count - 1) * 0.90)]
                        let scaleMax = max(1, samples.count >= 6 ? min(peak, max(p90 * 1.35, avg * 1.5)) : peak)
                        VStack(spacing: 3) {
                            HStack {
                                Text(String(format: "Avg %.0f %@", avg / unitDiv, unitLabel))
                                Spacer()
                                Text(String(format: "Peak %.0f %@", peak / unitDiv, unitLabel))
                            }
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(muted)
                            Canvas { ctx, size in
                                let avgY = size.height * (1 - 0.92 * min(1, avg / scaleMax))
                                var avgLine = Path()
                                avgLine.move(to: CGPoint(x: 0, y: avgY))
                                avgLine.addLine(to: CGPoint(x: size.width, y: avgY))
                                ctx.stroke(
                                    avgLine,
                                    with: .color(Color.primary.opacity(0.14)),
                                    style: StrokeStyle(lineWidth: 1, dash: [3, 3]))
                                var line = Path()
                                for (i, n) in samples.enumerated() {
                                    let pt = CGPoint(
                                        x: Double(i) * size.width / Double(samples.count - 1),
                                        y: size.height * (1 - 0.92 * min(1, max(0, n / scaleMax))))
                                    if i == 0 { line.move(to: pt) } else { line.addLine(to: pt) }
                                }
                                ctx.stroke(line, with: .color(blue), lineWidth: 1.5)
                                line.addLine(to: CGPoint(x: size.width, y: size.height))
                                line.addLine(to: CGPoint(x: 0, y: size.height))
                                line.closeSubpath()
                                ctx.fill(line, with: .color(blue.opacity(0.1)))
                            }.frame(height: 48)
                        }
                    }
                }.padding(11).background(
                    Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 13))
            }
            if row["fraction"] != nil {
                ProgressView(value: percent).progressViewStyle(.linear)
                let leftLabel: String = {
                    if row.num("total") > 0 {
                        let base = amountPair(row.num("bytes"), row.num("total"))
                        if row.num("fileCount") > 0 {
                            return base + " · File \(Int(row.num("fileIndex"))) of \(Int(row.num("fileCount")))"
                        }
                        return base
                    }
                    if row.num("sortTotal") > 0 {
                        return "\(Int(row.num("sorted"))) of \(Int(row.num("sortTotal"))) sorted"
                    }
                    if row.num("count") > 0 && row["verified"] != nil {
                        return "\(Int(row.num("verified"))) of \(Int(row.num("count"))) verified"
                    }
                    if row.num("count") > 0 && row["removed"] != nil {
                        return "\(Int(row.num("removed"))) of \(Int(row.num("count"))) removed"
                    }
                    if m.screen == .scan && !row.str("file").isEmpty {
                        return row.str("file")
                    }
                    return ""
                }()
                HStack(spacing: 8) {
                    Text(leftLabel).fontWeight(.semibold).lineLimit(1).truncationMode(.middle)
                    Spacer()
                    Text(String(format: "%.0f%%", percent * 100)).note().monospacedDigit()
                }
            } else {
                ProgressView().controlSize(.small)
            }
            if m.screen == .transfer {
                if phase == "Rechecking originals" {
                    Text("Server verified. Rechecking originals.").note()
                }
                if details {
                    if !row.str("file").isEmpty {
                        Text(row.str("file")).lineLimit(1).truncationMode(.middle).fontWeight(.medium)
                    }
                    if !row.str("path").isEmpty {
                        Text(m.prefs.libraryName + "/" + row.str("path")).font(
                            .system(size: 12, design: .monospaced)
                        ).foregroundStyle(muted).lineLimit(1).truncationMode(.middle)
                    }
                    if phase == "Copying", !row.str("bottleneck").isEmpty {
                        HStack {
                            glyph("gauge.with.dots.needle.50percent", muted)
                            Text("Throughput")
                            Spacer()
                            Text(row.str("bottleneck") == "card" ? "Card-limited" : "Network-limited").note()
                        }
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
                }
                Divider()
                HStack(spacing: 14) {
                    Button(details ? "Hide Details" : "Show Details") { details.toggle() }
                        .buttonStyle(.plain)
                        .foregroundStyle(linkBlue)
                    Spacer()
                    if !m.committing {
                        Button("Stop") {
                            m.stopTransfer()
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(.red.opacity(0.9))
                        .help("Stop & Keep Originals")
                    }
                    Button("Hide") { m.onHide() }
                        .buttonStyle(.plain)
                        .foregroundStyle(muted)
                }
            }
            if m.committing {
                Text("All files verified. Keep the device connected until originals are cleared.").note()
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
                if m.screen == .scan {
                    Button("Cancel Scan") {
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
                if ok && m.ejecting {
                    ProgressView().controlSize(.regular).frame(width: 31, height: 31)
                } else {
                    Image(systemName: ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill").font(
                        .system(size: 31)
                    ).foregroundStyle(ok ? green : .orange)
                }
                VStack(alignment: .leading, spacing: 3) {
                    Text(ok ? title : (m.stoppedByUser ? "Import stopped" : "Transfer stopped"))
                        .font(.system(size: 19, weight: .semibold))
                    Text(m.title).note()
                }
                Spacer()
                if !m.ejecting { gear }
            }
            if ok {
                let mediaNoun = m.slotCount(m.volume) > 1 ? "Camera" : "Card"
                let removedCount = r.int("removed")
                let totalCount = r.int("count")
                let quickCount = r.int("quickVerified")
                if m.ejecting {
                    Text("Keep the \(mediaNoun.lowercased()) connected until ejection finishes.").note()
                } else if m.ejected {
                    Text(
                        m.ready
                            ? "\(mediaNoun) ejected. Safe to disconnect."
                            : m.moving
                                ? "\(mediaNoun) ejected. \(quantity(removedCount, "original")) removed."
                                : "\(mediaNoun) ejected. Originals kept on the \(mediaNoun.lowercased())."
                    ).note()
                } else if !m.ejectError.isEmpty {
                    Text(m.ejectError).foregroundStyle(.orange)
                } else if m.devices[m.key(for: m.volume)] != nil && !m.ejecting {
                    Text("Still mounted. Eject before disconnecting.").note()
                }
                if m.ready && !m.moving && m.wholeCard && !m.thumbnails.isEmpty && !m.groups.isEmpty {
                    film
                }
                let resultHeading =
                    quickCount > 0 && quickCount == totalCount
                    ? "Matched on \(m.prefs.serverName)"
                    : "Verified on \(m.prefs.serverName)"
                heading(resultHeading, quantity(totalCount, "file"))
                let removedSummary = removedCount == 0 ? "All originals kept" : "\(removedCount) originals removed"
                let quickSuffix = quickCount > 0 ? " · \(quickCount) quick-matched" : ""
                Text(
                    "\(r.int("new")) copied · \(r.int("existing")) already there · \(removedSummary)"
                        + quickSuffix
                        + (r.num("elapsed") > 0
                            ? " · " + (r.num("bytes") > 0 ? amount(r.num("bytes")) + " in " : "")
                                + formatDuration(r.num("elapsed"))
                            : "")
                ).note()
                if !m.completedHeld.isEmpty {
                    Button(
                        held
                            ? "Hide Skipped Files"
                            : "\(quantity(m.completedHeld.count, "skipped file")) remained on card — review before formatting"
                    ) { held.toggle() }
                    .buttonStyle(.plain).foregroundStyle(.orange).font(.system(size: 12))
                    if held {
                        ScrollView {
                            Text(m.completedHeld.joined(separator: "\n")).note().textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }.frame(maxHeight: min(96, CGFloat(m.completedHeld.count) * 18 + 6))
                    }
                }
                if !r.str("lightroomError").isEmpty {
                    Text(r.str("lightroomError")).foregroundStyle(.orange).font(.system(size: 12))
                        .fixedSize(horizontal: false, vertical: true)
                }
                if m.linked {
                    let checked = m.backup.int("verified")
                    let total = m.backup.int("count")
                    heading(
                        "Backup",
                        total > 0
                            ? "\(checked) of \(total) verified"
                            : m.backup.isEmpty ? "Checking…" : "Unavailable")
                    if m.backup.int("mismatched") > 0 {
                        Text("A backup checksum differs. Keep the originals and review the receipt.")
                            .foregroundStyle(.orange)
                    } else if total > checked {
                        Text("Waiting for the scheduled backup. Recheck in Library Health.").note()
                    }
                }
                if r.int("videos") > 0 {
                    heading("Videos saved", quantity(r.int("videos"), "clip"))
                }
                if m.awaiting {
                    Divider()
                    let total = (r["photos"] as? [String])?.count ?? 0
                    let ready = m.preview.int("ready")
                    heading("Lightroom Classic", "\(ready) of \(total) previews")
                    if !m.ready {
                        ProgressView(value: Double(ready), total: Double(max(1, total)))
                        Text(
                            m.lightroomMode == "paused"
                                ? "Imports are paused in Lightroom."
                                : m.preview.num("blocked") > 0
                                    ? "Some matching files are outside the automatic import queue. Review them in Lightroom."
                                    : m.preview["error"] != nil
                                        ? "Couldn’t check previews. Check the share and catalog."
                                        : m.lightroomMode == "manual"
                                            ? "Open Lightroom Classic to finish importing."
                                            : "Waiting for import and preview confirmation."
                        ).note()
                    }
                }
                if let folders = r["folders"] as? [String] {
                    HStack(alignment: .bottom) {
                        pathSummary(folders, label: "Saved to")
                        Spacer()
                        if let first = folders.first, m.destinationFolderURL(first) != nil {
                            Button("Open Folder") { _ = m.openDestinationFolder(first) }
                                .controlSize(.small)
                        }
                    }
                    DisclosureGroup("Show Folders") {
                        ForEach(folders, id: \.self) { folder in
                            Text(folder + "/").note().textSelection(.enabled)
                        }
                    }.font(.callout)
                }
                if m.canEject {
                    let ejectTitle = !m.ejectError.isEmpty
                        ? "Retry Eject"
                        : (m.slotCount(m.volume) > 1 ? "Eject Camera" : "Eject Card")
                    Button(ejectTitle) { m.eject() }
                        .buttonStyle(ButtonLook(primary: !m.ejectError.isEmpty))
                }
                if !m.ejecting && !m.ejected && m.reviews[m.key(for: m.volume)] != nil && !m.groups.isEmpty {
                    let other = m.otherMedia
                    let label =
                        other == .photos
                        ? "Review Photos" : other == .videos ? "Review Videos" : "Review Files"
                    Button {
                        m.review(m.volume, choice: other)
                    } label: {
                        HStack {
                            Text(label).fontWeight(.medium)
                            Spacer()
                            if other == .photos { Text(quantity(m.pics.count, "photo")).note() }
                            if other == .videos { Text(quantity(m.movies.count, "video")).note() }
                            Image(systemName: "chevron.right")
                        }.foregroundStyle(linkBlue).contentShape(Rectangle())
                    }.buttonStyle(.plain).insetBox()
                }
            } else {
                Text(m.detail).note().textSelection(.enabled)
            }
            HStack {
                let hasReceipt = !m.receipt.isEmpty && FileManager.default.fileExists(atPath: m.receipt)
                if hasReceipt { Button("Receipt") { revealReceipts() }.buttonStyle(ButtonLook()) }
                let canRescan = !ok && m.devices[m.key(for: m.volume)] != nil
                if canRescan {
                    Button("Rescan") { m.scan(m.volume) }.buttonStyle(ButtonLook(primary: true))
                }
                if ok && m.awaiting && LibraryLink.appURL != nil {
                    Button("Open Lightroom") { LibraryLink.open() }.buttonStyle(ButtonLook(primary: m.ready))
                        .frame(width: 153)
                }
                let donePrimary = ok ? (!m.ready && m.ejectError.isEmpty) : !canRescan
                Button(m.pending.isEmpty ? "Done" : "Next") { m.reset() }.buttonStyle(
                    ButtonLook(primary: donePrimary))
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
        }.font(.system(size: 13)).foregroundStyle(ink).padding(19).frame(width: 426)
        .fixedSize(horizontal: false, vertical: true)
        .background(
            Color(nsColor: .windowBackgroundColor).opacity(0.45)
        )
        .onChange(of: m.screen) {
            details = false
            expanded = false
            held = false
            fileFilter = 0
        }
    }
}
