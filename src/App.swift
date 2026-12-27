import AppKit
import Darwin
import SwiftUI

final class FloatingPanel: NSPanel {
    override var canBecomeKey: Bool { true }
}
final class SizingHostingView<Content: View>: NSHostingView<Content> {
    var onSizeChange: (() -> Void)?
    override func layout() {
        super.layout()
        onSizeChange?()
    }
    override func invalidateIntrinsicContentSize() {
        super.invalidateIntrinsicContentSize()
        onSizeChange?()
    }
}
@main final class App: NSObject, NSApplicationDelegate, NSWindowDelegate {
    static func main() {
        signal(SIGPIPE, SIG_IGN)
        let app = NSApplication.shared
        let delegate = App()
        app.setActivationPolicy(.accessory)
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }
    var item: NSStatusItem!
    var panel: FloatingPanel!
    var host: SizingHostingView<Panel>!
    var scroll: NSScrollView!
    private var positioning = false
    let model = Agent()
    var timer: Timer?
    var libraryTimer: Timer?
    var alertTimer: Timer?
    private var applyingAlerts = false
    private var inspecting = false
    private func pollAlertDecisions() {
        let prefs = model.prefs
        guard !applyingAlerts, !inspecting, !model.busy, LibraryLink.hasOpenAlerts,
            LibraryLink.supportsHistory, LibraryLink.matches(prefs)
        else { return }
        applyingAlerts = true
        DispatchQueue.global(qos: .utility).async {
            let applied = LibraryLink.applyPendingDecisions(prefs)
            DispatchQueue.main.async {
                self.applyingAlerts = false
                if applied { self.inspectLibrary() }
            }
        }
    }
    private func inspectLibrary() {
        let prefs = model.prefs
        guard !inspecting, !applyingAlerts, !model.busy, LibraryLink.supportsHistory, LibraryLink.matches(prefs) else { return }
        inspecting = true
        DispatchQueue.global(qos: .utility).async {
            LibraryLink.inspect(prefs)
            DispatchQueue.main.async {
                self.inspecting = false
                self.model.refreshLinkState()
                NotificationCenter.default.post(name: LibraryLink.checked, object: nil)
            }
        }
    }
    var settingsWindow: NSWindow?
    var historyWindow: NSWindow?
    private var settingsRouter = SettingsRouter()
    private var historyRouter = HistoryRouter()
    private var settingsReadOnly = false
    private(set) var currentStatusSymbol = "sdcard"
    private var saved: Preferences?
    private var keyMonitor: Any?
    private var layoutScheduled = false

    var listeners = [NSObjectProtocol]()
    func applicationDidFinishLaunching(_ n: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.image = NSImage(
            systemSymbolName: "sdcard", accessibilityDescription: "Move & Copy")
        item.button?.toolTip = "Move & Copy"
        item.button?.target = self
        item.button?.action = #selector(toggle)
        item.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        host = SizingHostingView(rootView: Panel(m: model))
        host.sizingOptions = [.intrinsicContentSize]
        panel = FloatingPanel(
            contentRect: NSRect(x: 0, y: 0, width: 426, height: 250),
            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        let effect = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: 426, height: 250))
        effect.material = .popover
        effect.blendingMode = .behindWindow
        effect.state = .active
        effect.wantsLayer = true
        effect.layer?.cornerRadius = 23
        effect.layer?.masksToBounds = true
        effect.layer?.borderWidth = 1
        effect.layer?.borderColor = NSColor.separatorColor.withAlphaComponent(0.35).cgColor
        scroll = NSScrollView(frame: effect.bounds)
        scroll.autoresizingMask = [.width, .height]
        scroll.hasVerticalScroller = true
        scroll.scrollerStyle = .overlay
        scroll.drawsBackground = false
        scroll.documentView = host
        effect.addSubview(scroll)
        panel.contentView = effect
        model.onShow = { [weak self] in self?.show() }
        model.onHide = { [weak self] in self?.panel.orderOut(nil) }
        model.onSettings = { [weak self] in self?.openSettings() }
        model.onHistory = { [weak self] tab in self?.openHistory(tab) }
        model.onMenuUpdate = { [weak self] in self?.updateStatusItem() }
        host.onSizeChange = { [weak self] in
            guard let self, !self.positioning, self.panel.isVisible, !self.layoutScheduled else { return }
            self.layoutScheduled = true
            DispatchQueue.main.async {
                self.layoutScheduled = false
                guard self.panel.isVisible else { return }
                self.position()
            }
        }
        listeners.append(
            NotificationCenter.default.addObserver(
                forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
            ) { [weak self] _ in
                guard let self, self.panel.isVisible else { return }
                self.position()
            }
        )
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self else { return event }
            let mods = event.modifierFlags.intersection([.command, .option, .control, .shift])
            if mods.isEmpty && self.panel.isVisible && self.settingsWindow == nil
                && self.historyWindow == nil && self.panel.attachedSheet == nil
                && (event.window == nil || event.window === self.panel)
            {
                if event.keyCode == 53 {
                    self.panel.orderOut(nil)
                    return nil
                }
                if (event.keyCode == 36 || event.keyCode == 76) && self.model.screen == .choose
                    && self.model.available && !self.model.reviewing
                {
                    let wantMove = self.model.prefs.defaultMove && !self.model.prefs.copyOnly
                        && self.model.volume.flag("writable")
                    if wantMove {
                        if self.model.prefs.confirmMove {
                            self.model.confirmMovePrompt = true
                        } else {
                            self.model.begin(true)
                        }
                    } else {
                        self.model.begin(false)
                    }
                    return nil
                }
                if event.keyCode == 49 && self.model.screen == .transfer {
                    self.model.togglePause()
                    return nil
                }
            }
            guard mods == .command, let key = event.charactersIgnoringModifiers?.lowercased() else { return event }
            if key == "," {
                self.openSettings()
                return nil
            }
            if key == "q" {
                NSApp.terminate(nil)
                return nil
            }
            if key == "r" && self.panel.isVisible && self.settingsWindow == nil
                && self.model.screen == .choose && !self.model.volume.isEmpty
            {
                self.model.scan(self.model.volume)
                return nil
            }
            if let window = self.settingsWindow, key == "w" {
                window.performClose(nil)
                return nil
            }
            if let window = self.historyWindow, key == "w" {
                window.performClose(nil)
                return nil
            }
            if self.settingsWindow != nil {
                if let selector = [
                    "a": #selector(NSText.selectAll(_:)), "c": #selector(NSText.copy(_:)),
                    "v": #selector(NSText.paste(_:)), "x": #selector(NSText.cut(_:)),
                ][key],
                    NSApp.sendAction(selector, to: nil, from: nil)
                {
                    return nil
                }
            }
            return event
        }
        let nc = NSWorkspace.shared.notificationCenter
        for name in [
            NSWorkspace.didMountNotification, NSWorkspace.didUnmountNotification,
            NSWorkspace.didRenameVolumeNotification,
        ] {
            listeners.append(
                nc.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                    guard let url = note.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return }
                    if name == NSWorkspace.didUnmountNotification {
                        self?.model.unmount(url.path)
                    } else {
                        if let old = note.userInfo?[NSWorkspace.oldVolumeURLUserInfoKey] as? URL {
                            self?.model.unmount(old.path)
                        }
                        if let self { self.model.detect(url, auto: self.model.prefs.scanOnConnect) }
                    }
                })
        }
        if model.configured && Agent.dependencies {
            model.discover()
        } else {
            openSettings()
        }
        listeners.append(
            NotificationCenter.default.addObserver(
                forName: LibraryLink.arrival, object: nil, queue: .main
            ) { [weak self] _ in self?.inspectLibrary() }
        )
        inspectLibrary()
        libraryTimer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { [weak self] _ in
            self?.inspectLibrary()
        }
        libraryTimer?.tolerance = 30
        alertTimer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
            self?.pollAlertDecisions()
        }
        alertTimer?.tolerance = 5
        if CommandLine.arguments.contains("--show") { show() }
    }
    func openHistory(_ tab: HistoryTab = .history) {
        let effective: HistoryTab = model.linked ? tab : .history
        historyRouter.tab = effective
        if let window = historyWindow {
            window.title = model.linked ? "Activity" : "Recent Imports"
            NSApp.activate()
            window.makeKeyAndOrderFront(nil)
            return
        }
        panel.orderOut(nil)
        let view = HistoryView(
            prefs: model.prefs,
            router: historyRouter,
            activeReceipt: model.screen == .transfer ? model.receipt : ""
        ) { [weak self] in
            self?.historyWindow?.close()
        }
        let window = NSWindow(contentViewController: NSHostingController(rootView: view))
        window.title = model.linked ? "Activity" : "Recent Imports"
        window.styleMask = [.titled, .closable, .resizable, .miniaturizable]
        window.setContentSize(
            NSSize(width: 640, height: min(560, (NSScreen.main?.visibleFrame.height ?? 700) - 80)))
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()
        historyWindow = window
        NSApp.activate()
        window.makeKeyAndOrderFront(nil)
    }
    func openSettings() {
        let readOnly = model.busy
        let requested = model.settingsPage
        model.settingsPage = nil
        if let window = settingsWindow {
            if let requested {
                settingsRouter.page = requested
            }
            NSApp.activate()
            window.makeKeyAndOrderFront(nil)
            return
        }
        panel.orderOut(nil)
        settingsReadOnly = readOnly
        if !readOnly { model.settings = true }
        let page = requested ?? (model.configured ? .general : .server)
        let reason =
            model.screen == .scan
            ? "a scan is in progress"
            : (model.ejecting || !model.ejectingDevices.isEmpty)
                ? "a device is ejecting"
                : "a transfer is in progress"
        settingsRouter.page = page
        let view = SettingsView(
            draft: model.prefs, router: settingsRouter, readOnly: readOnly, lockReason: reason
        ) { [weak self] next in
            self?.saved = next
            self?.settingsWindow?.close()
        }
        let window = NSWindow(contentViewController: NSHostingController(rootView: view))
        window.title = "Move & Copy Settings"
        window.styleMask = [.titled, .closable, .resizable, .miniaturizable]
        window.setContentSize(
            NSSize(width: 740, height: min(650, (NSScreen.main?.visibleFrame.height ?? 740) - 65)))
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()
        settingsWindow = window
        NSApp.activate()
        window.makeKeyAndOrderFront(nil)
    }
    func windowWillClose(_ notification: Notification) {
        if notification.object as? NSWindow === historyWindow {
            historyWindow = nil
            return
        }
        guard notification.object as? NSWindow === settingsWindow else { return }
        settingsWindow = nil
        let wasReadOnly = settingsReadOnly
        settingsReadOnly = false
        let next = saved
        saved = nil
        if !wasReadOnly {
            model.closeSettings(next)
            if next != nil { inspectLibrary() }
        }
    }
    func updateStatusItem() {
        guard let button = item?.button else { return }
        let symbol: String
        var label = ""
        var tip = "Move & Copy"
        switch model.screen {
        case .idle:
            symbol = model.devices.isEmpty ? "sdcard" : "sdcard.fill"
        case .choose:
            symbol = "sdcard.fill"
            tip = "Move & Copy — Ready to review"
        case .scan:
            symbol = "sdcard"
            let pct = Int(round(min(1, max(0, model.status.num("fraction"))) * 100))
            label = pct > 0 ? " \(pct)%" : " …"
            tip = pct > 0 ? "Move & Copy — Scanning \(pct)%" : "Move & Copy — Scanning…"
        case .transfer:
            let phase = model.status.str("phase")
            let paused = model.pauseRequested || phase == "Paused"
            symbol = paused ? "pause.circle.fill" : "arrow.up.circle.fill"
            let pct = Int(round(min(1, max(0, model.status.num("fraction"))) * 100))
            label = pct > 0 ? " \(pct)%" : " …"
            let stageWord: String =
                paused
                ? "Paused"
                : phase.hasPrefix("Waiting for photo sorting")
                    ? "Sorting"
                    : phase.hasPrefix("Verifying")
                        ? "Verifying"
                        : phase == "Rechecking originals"
                            ? "Rechecking"
                            : phase.hasPrefix("Removing")
                                ? "Removing originals"
                                : "Copying"
            tip = pct > 0 ? "Move & Copy — \(stageWord) \(pct)%" : "Move & Copy — \(stageWord)…"
        case .done:
            if model.ejecting {
                symbol = "eject.circle.fill"
                label = " …"
                tip = "Move & Copy — Ejecting…"
            } else if !model.ejectError.isEmpty {
                symbol = "exclamationmark.triangle.fill"
                tip = "Move & Copy — Eject failed"
            } else {
                symbol = "checkmark.circle.fill"
                tip = model.ejected ? "Move & Copy — Safe to disconnect" : "Move & Copy — Import complete"
            }
        case .error:
            symbol = "exclamationmark.triangle.fill"
            tip = model.stoppedByUser ? "Move & Copy — Import stopped" : "Move & Copy — Transfer stopped"
        }
        currentStatusSymbol = symbol
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: tip)
        button.toolTip = tip
        if label.isEmpty {
            button.attributedTitle = NSAttributedString(string: "")
        } else {
            button.attributedTitle = NSAttributedString(
                string: label,
                attributes: [
                    .font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
                ])
        }
    }
    func position() {
        guard let screen = item.button?.window?.screen ?? NSScreen.main else { return }
        let bounds = screen.visibleFrame
        let width: CGFloat = 426
        positioning = true
        defer { positioning = false }
        let rawFit = ceil(host.fittingSize.height)
        let fit = rawFit > 0 ? rawFit : 250
        let height = min(bounds.height - 18, max(120, fit))
        let midX = item.button?.window?.frame.midX ?? (bounds.maxX - width / 2)
        let x = max(bounds.minX + 8, min(bounds.maxX - width - 10, round(midX - width / 2)))
        let frame = NSRect(x: x, y: bounds.maxY - height - 7, width: width, height: height)
        if panel.frame != frame || host.frame.size != NSSize(width: width, height: fit) || host.frame.origin != .zero {
            host.frame = NSRect(x: 0, y: 0, width: width, height: fit)
            panel.setFrame(frame, display: true)
            if fit <= height {
                scroll.contentView.scroll(to: .zero)
                scroll.reflectScrolledClipView(scroll.contentView)
            }
            panel.invalidateShadow()
        }
    }
    func show() {
        if settingsWindow != nil && !model.busy {
            openSettings()
            return
        }
        if model.screen == .idle { model.health() }
        model.refreshLinkState()
        position()
        panel.makeKeyAndOrderFront(nil)
        DispatchQueue.main.async { [weak self] in
            guard let self, self.panel.isVisible else { return }
            self.position()
        }
    }
    @objc func toggle() {
        let ev = NSApp.currentEvent
        if ev?.type == .rightMouseUp || ev?.modifierFlags.contains(.control) == true {
            showContextMenu()
            return
        }
        if panel.isVisible { panel.orderOut(nil) } else { show() }
    }
    private func showContextMenu() {
        let menu = NSMenu()
        if model.busy {
            let currentItem = NSMenuItem(title: "Show Current Import", action: #selector(menuShowCurrent), keyEquivalent: "")
            currentItem.target = self
            menu.addItem(currentItem)
            menu.addItem(.separator())
        } else if !model.devices.isEmpty && !model.settings {
            for path in model.devices.keys.sorted() {
                if let dev = model.devices[path] {
                    let actionTitle = (model.reviews[path] == nil ? "Scan " : "Review ") + model.deviceTitle(dev)
                    let mi = NSMenuItem(title: actionTitle, action: #selector(menuReviewDevice(_:)), keyEquivalent: "")
                    mi.target = self
                    mi.representedObject = path
                    menu.addItem(mi)
                }
            }
            menu.addItem(.separator())
        }
        let historyItem = NSMenuItem(title: "Recent Imports", action: #selector(menuHistory), keyEquivalent: "")
        historyItem.target = self
        menu.addItem(historyItem)
        if model.linked {
            let healthItem = NSMenuItem(title: "Library Health", action: #selector(menuHealth), keyEquivalent: "")
            healthItem.target = self
            menu.addItem(healthItem)
        }
        menu.addItem(.separator())
        let settingsItem = NSMenuItem(title: "Settings…", action: #selector(menuSettings), keyEquivalent: ",")
        settingsItem.target = self
        menu.addItem(settingsItem)
        menu.addItem(.separator())
        let quitItem = NSMenuItem(title: "Quit Move & Copy", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        menu.addItem(quitItem)
        if let button = item.button {
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: button.bounds.height + 4), in: button)
        }
    }
    @objc private func menuShowCurrent() { show() }
    @objc private func menuReviewDevice(_ sender: NSMenuItem) {
        if let path = sender.representedObject as? String, let v = model.devices[path] {
            model.review(v)
        }
    }
    @objc private func menuHistory() { model.openHistory(.history) }
    @objc private func menuHealth() { model.openHistory(.health) }
    @objc private func menuSettings() { openSettings() }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        show()
        return true
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if model.committing || model.ejecting || !model.ejectingDevices.isEmpty {
            return .terminateCancel
        }
        model.cancel()
        return .terminateNow
    }
}
