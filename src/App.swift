import AppKit
import Darwin
import SwiftUI

final class FloatingPanel: NSPanel {
    override var canBecomeKey: Bool { true }
}
@main final class App: NSObject, NSApplicationDelegate {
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
    var host: NSHostingView<Panel>!
    let model = Agent()
    var timer: Timer?
    var listeners = [NSObjectProtocol]()
    func applicationDidFinishLaunching(_ n: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.image = NSImage(systemSymbolName: "sdcard", accessibilityDescription: "Move & Copy")
        item.button?.toolTip = "Move & Copy"
        item.button?.target = self
        item.button?.action = #selector(toggle)
        host = NSHostingView(rootView: Panel(m: model))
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
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.scrollerStyle = .overlay
        scroll.drawsBackground = false
        scroll.documentView = host
        scroll.wantsLayer = true
        scroll.layer?.cornerRadius = 23
        scroll.layer?.masksToBounds = true
        panel.contentView = scroll
        model.onShow = { [weak self] in self?.show() }
        model.onHide = { [weak self] in self?.panel.orderOut(nil) }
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
                        self?.model.detect(url, auto: true)
                    }
                })
        }
        if model.configured && Agent.dependencies {
            model.discover()
        } else {
            model.settings = true
            show()
        }
        timer = Timer.scheduledTimer(withTimeInterval: 0.16, repeats: true) { [weak self] _ in
            guard let self = self, self.panel.isVisible else { return }
            self.position()
        }
        if CommandLine.arguments.contains("--show") { show() }
    }
    func position() {
        guard let screen = item.button?.window?.screen ?? NSScreen.main else { return }
        let bounds = screen.visibleFrame
        let width: CGFloat = 426
        let fit = ceil(host.intrinsicContentSize.height)
        let height = min(bounds.height - 18, max(120, fit))
        let right = item.button?.window?.frame.maxX ?? bounds.maxX
        let x = max(bounds.minX + 8, min(bounds.maxX - width - 10, right - width + 68))
        let frame = NSRect(x: x, y: bounds.maxY - height - 7, width: width, height: height)
        if panel.frame != frame || host.frame.height != fit {
            host.setFrameSize(NSSize(width: width, height: fit))
            panel.setFrame(frame, display: true)
            panel.invalidateShadow()
        }
    }
    func show() {
        if model.screen == .idle { model.health() }
        position()
        panel.makeKeyAndOrderFront(nil)
    }
    @objc func toggle() { if panel.isVisible { panel.orderOut(nil) } else { show() } }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        show()
        return true
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if model.committing { return .terminateCancel }
        model.cancel()
        return .terminateNow
    }
}
