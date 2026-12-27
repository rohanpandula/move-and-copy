"""Comprehensive visual & interactive audit harness for Move & Copy.

Uses bundle ID com.rohanpandula.MoveCopyHarness, MC_SUPPORT_DIR synthetic receipts,
and disposable fixtures only. Never touches real SD cards, live Tower files,
real Application Support receipts, or com.rohanpandula.MoveCopy defaults.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
src = here.parent / "src"
app = here.parent / "Harness.app"

out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else (here / "snapshots" / "pre")
out_dir.mkdir(parents=True, exist_ok=True)

if app.exists():
    shutil.rmtree(app)
shutil.copytree(here.parent / "Move & Copy.app", app)
r = app / "Contents/Resources"
shutil.copy2(src / "library.py", r)
subprocess.run(
    [
        "/usr/bin/plutil",
        "-replace",
        "CFBundleIdentifier",
        "-string",
        "com.rohanpandula.MoveCopyHarness",
        str(app / "Contents/Info.plist"),
    ],
    check=True,
)

swift_src = (src / "App.swift").read_text()
cut_marker = "        if model.configured && Agent.dependencies"
harness_body = r"""
        let outDir = URL(fileURLWithPath: ProcessInfo.processInfo.environment["MC_AUDIT_OUT"] ?? ".")
        let store = UserDefaults.standard
        store.removePersistentDomain(forName: Bundle.main.bundleIdentifier!)

        func snapPanel(_ name: String, checkResize: Bool = true) {
            let view = self.panel.contentView ?? self.host!
            view.layoutSubtreeIfNeeded()
            let fit = ceil(self.host.fittingSize.height)
            let screenH = (self.item.button?.window?.screen ?? NSScreen.main)?.visibleFrame.height ?? 900
            let expected = min(screenH - 18, max(120, fit))
            print("PANEL", name, "fit=\(fit)", "panel=\(self.panel.frame.size)", "expected=\(expected)")
            if checkResize && abs(self.panel.frame.height - expected) > 1 {
                fputs("HEIGHT_MISMATCH \(name) panel=\(self.panel.frame.height) expected=\(expected) fit=\(fit)\n", stderr)
                exit(1)
            }
            if let image = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                view.cacheDisplay(in: view.bounds, to: image)
                try! image.representation(using: .png, properties: [:])!
                    .write(to: outDir.appendingPathComponent(name + ".png"))
            }
        }

        func snapWindow(_ win: NSWindow, _ name: String) {
            let view = win.contentView!
            view.layoutSubtreeIfNeeded()
            print("WINDOW", name, "size=\(view.bounds.size)")
            if let fg = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                view.cacheDisplay(in: view.bounds, to: fg)
                let size = view.bounds.size
                let outImg = NSImage(size: size)
                outImg.lockFocus()
                win.effectiveAppearance.performAsCurrentDrawingAppearance {
                    NSColor.windowBackgroundColor.setFill()
                    NSRect(origin: .zero, size: size).fill()
                }
                fg.draw(in: NSRect(origin: .zero, size: size))
                outImg.unlockFocus()
                if let tiff = outImg.tiffRepresentation,
                   let rep = NSBitmapImageRep(data: tiff),
                   let png = rep.representation(using: .png, properties: [:]) {
                    try! png.write(to: outDir.appendingPathComponent(name + ".png"))
                }
            }
        }

        func mountPanel(_ root: Panel) {
            let fresh = SizingHostingView(rootView: root)
            fresh.sizingOptions = [.intrinsicContentSize]
            fresh.onSizeChange = host.onSizeChange
            host = fresh
            scroll.documentView = fresh
            fresh.layoutSubtreeIfNeeded()
            position()
        }

        // Verify menu bar icon states (MB-01)
        func checkStatus(_ label: String, expectSymbol: String, expectTitle: String) {
            updateStatusItem()
            let gotTitle = item.button?.attributedTitle.string ?? ""
            let gotSym = self.currentStatusSymbol
            print("STATUS", label, "sym=\(gotSym)", "title=\(gotTitle.debugDescription)", "expected=\(expectSymbol):\(expectTitle.debugDescription)")
            if gotTitle != expectTitle || gotSym != expectSymbol || item.button?.image == nil {
                fputs("STATUS_MISMATCH \(label) got=\(gotSym):\(gotTitle.debugDescription) expected=\(expectSymbol):\(expectTitle.debugDescription)\n", stderr)
                exit(1)
            }
        }

        // Base preferences (never points at real Tower)
        var base = Preferences()
        base.host = "demo-nas"
        base.library = "/mnt/media"
        base.scanAtLaunch = false
        base.scanOnConnect = false
        base.save(store)
        model.settings = true
        model.closeSettings(base)

        // Check MB-01 states
        model.devices.removeAll()
        model.screen = .idle
        checkStatus("idle_empty", expectSymbol: "sdcard", expectTitle: "")
        model.devices["/Volumes/CARD1"] = ["path": "/Volumes/CARD1", "name": "CARD1", "card": true, "writable": true]
        checkStatus("idle_connected", expectSymbol: "sdcard.fill", expectTitle: "")
        model.screen = .scan
        model.status = ["phase": "Looking for photos and videos"]
        checkStatus("scan_indeterminate", expectSymbol: "sdcard", expectTitle: " …")
        model.status = ["phase": "Checking photos", "fraction": 0.42]
        checkStatus("scan_42", expectSymbol: "sdcard", expectTitle: " 42%")
        model.screen = .transfer
        model.status = ["phase": "Copying", "fraction": 0.73]
        checkStatus("transfer_73", expectSymbol: "arrow.up.circle.fill", expectTitle: " 73%")
        model.pauseRequested = true
        checkStatus("transfer_paused", expectSymbol: "pause.circle.fill", expectTitle: " 73%")
        model.pauseRequested = false
        model.screen = .done
        model.ejecting = false
        model.ejectError = ""
        checkStatus("done", expectSymbol: "checkmark.circle.fill", expectTitle: "")
        model.ejecting = true
        checkStatus("done_ejecting", expectSymbol: "eject.circle.fill", expectTitle: " …")
        model.ejecting = false
        model.ejectError = "Failed"
        checkStatus("done_eject_error", expectSymbol: "exclamationmark.triangle.fill", expectTitle: "")
        model.ejectError = ""
        model.screen = .error
        checkStatus("error", expectSymbol: "exclamationmark.triangle.fill", expectTitle: "")

        // Prepare realistic messy fixtures
        let dualCam: J = [
            "path": "camera://usb:054c:0fc9:TEST",
            "card": true,
            "uuid": "SLOT1+SLOT2",
            "node": "disk8s1",
            "writable": true,
            "name": "ILCE-7RM6",
            "camera": "ILCE-7RM6",
            "usb_group": "usb:054c:0fc9:TEST",
            "expected_slots": 2,
            "slots": [
                ["path": "/Volumes/Untitled", "card": true, "uuid": "SLOT1", "node": "disk8s1", "writable": true, "name": "Untitled"],
                ["path": "/Volumes/Untitled 1", "card": true, "uuid": "SLOT2", "node": "disk9s1", "writable": true, "name": "Untitled 1"],
            ],
        ]
        let longCard: J = [
            "path": "/Volumes/EOS_DIGITAL_VACATION_BACKUP_2026_CARD_A",
            "card": true,
            "uuid": "CARD-LONG-1",
            "node": "disk10s1",
            "writable": true,
            "name": "EOS_DIGITAL_VACATION_BACKUP_2026_CARD_A",
            "camera": "",
        ]
        let ssdDrive: J = [
            "path": "/Volumes/SanDisk Extreme Pro 4TB Portable SSD",
            "card": false,
            "uuid": "SSD-1",
            "node": "disk11s1",
            "writable": true,
            "name": "SanDisk Extreme Pro 4TB Portable SSD",
            "camera": "",
        ]

        let messyGroups: [J] = [
            [
                "kind": "photo", "day": "2026-12-25", "category": "raw",
                "files": [["rel": "Slot 1/DCIM/100MSDCF/DSC09876_VeryLongShootName_Portrait_HDR.ARW", "disk_rel": "DCIM/100MSDCF/DSC09876_VeryLongShootName_Portrait_HDR.ARW", "slot": 0, "sig": [1, 1, 64_200_000], "exists": false]],
            ],
            [
                "kind": "photo", "day": "2026-12-26", "category": "raw",
                "files": [["rel": "Slot 1/DCIM/100MSDCF/DSC09877.ARW", "disk_rel": "DCIM/100MSDCF/DSC09877.ARW", "slot": 0, "sig": [1, 2, 62_100_000], "exists": true, "dest": "sorted/2026-12-26/raw/DSC09877.ARW"]],
            ],
            [
                "kind": "photo", "day": "2027-02-14", "category": "jpg",
                "files": [["rel": "Slot 2/DCIM/101MSDCF/DSC09878.JPG", "disk_rel": "DCIM/101MSDCF/DSC09878.JPG", "slot": 1, "sig": [2, 3, 18_400_000], "exists": false]],
            ],
            [
                "kind": "photo", "day": "2026-12-23", "category": "heif",
                "files": [["rel": "Slot 2/DCIM/101MSDCF/DSC09879.HIF", "disk_rel": "DCIM/101MSDCF/DSC09879.HIF", "slot": 1, "sig": [2, 4, 14_900_000], "exists": false]],
            ],
            [
                "kind": "video", "day": "2026-12-25", "category": "video",
                "files": [
                    ["rel": "Slot 1/PRIVATE/M4ROOT/CLIP/C0942_Sony_FX3_4K60_SLog3_LongClipName_20261225.MP4", "disk_rel": "PRIVATE/M4ROOT/CLIP/C0942_Sony_FX3_4K60_SLog3_LongClipName_20261225.MP4", "slot": 0, "sig": [1, 5, 2_450_000_000], "exists": false, "dest": "sorted/2026-12-25/video/C0942_Sony_FX3_4K60_SLog3_LongClipName_20261225.MP4"],
                    ["rel": "Slot 1/PRIVATE/M4ROOT/CLIP/C0942M01.XML", "disk_rel": "PRIVATE/M4ROOT/CLIP/C0942M01.XML", "slot": 0, "sig": [1, 6, 4_096], "exists": false, "dest": "sorted/2026-12-25/video/C0942M01.XML"],
                    ["rel": "Slot 1/PRIVATE/M4ROOT/THMBNL/C0942T01.JPG", "disk_rel": "PRIVATE/M4ROOT/THMBNL/C0942T01.JPG", "slot": 0, "sig": [1, 7, 128_000], "exists": false, "dest": "sorted/2026-12-25/video/C0942T01.JPG"],
                ],
            ],
            [
                "kind": "video", "day": "2026-12-24", "category": "video",
                "files": [
                    ["rel": "Slot 2/PRIVATE/M4ROOT/CLIP/C0943.MP4", "disk_rel": "PRIVATE/M4ROOT/CLIP/C0943.MP4", "slot": 1, "sig": [2, 8, 1_850_000_000], "exists": true, "dest": "sorted/2026-12-24/video/C0943.MP4"],
                    ["rel": "Slot 2/PRIVATE/M4ROOT/CLIP/C0943M01.XML", "disk_rel": "PRIVATE/M4ROOT/CLIP/C0943M01.XML", "slot": 1, "sig": [2, 9, 4_096], "exists": false, "dest": "sorted/2026-12-24/video/C0943M01.XML"],
                ],
            ],
            [
                "kind": "photo", "day": "2026-12-22", "category": "raw",
                "files": [["rel": "Slot 2/DCIM/102MSDCF/DSC09880.ARW", "disk_rel": "DCIM/102MSDCF/DSC09880.ARW", "slot": 1, "sig": [2, 10, 61_000_000], "exists": false]],
            ],
        ]

        var step = 0
        var activeSettingsWin: NSWindow? = nil
        func openAuditSettings(_ page: SettingsPage, prefs: Preferences, readOnly: Bool = false, size: NSSize = NSSize(width: 740, height: 650)) {
            activeSettingsWin?.close()
            let view = SettingsView(draft: prefs, page: page, readOnly: readOnly) { _ in }
            let win = NSWindow(contentViewController: NSHostingController(rootView: view))
            win.title = "Move & Copy Settings"
            win.styleMask = [.titled, .closable, .resizable, .miniaturizable]
            win.setContentSize(size)
            win.isReleasedWhenClosed = false
            win.center()
            win.makeKeyAndOrderFront(nil)
            activeSettingsWin = win
        }
        func openAuditHistory(prefs: Preferences) {
            activeSettingsWin?.close()
            let router = HistoryRouter(.history)
            let view = HistoryView(prefs: prefs, router: router) {}
            let win = NSWindow(contentViewController: NSHostingController(rootView: view))
            win.title = "Recent Imports"
            win.styleMask = [.titled, .closable, .resizable, .miniaturizable]
            win.setContentSize(NSSize(width: 640, height: 520))
            win.isReleasedWhenClosed = false
            win.center()
            win.makeKeyAndOrderFront(nil)
            activeSettingsWin = win
        }

        // Prevent closeSettings(...) from triggering async health() requests in the offline visual harness.
        model.onShow = { [weak self] in
            self?.position()
            self?.panel.makeKeyAndOrderFront(nil)
        }
        // Start step machine
        model.devices.removeAll()
        model.capacities.removeAll()
        model.online = ""
        model.serverFreeBytes = 0
        model.screen = .idle
        var emptyPrefs = Preferences()
        emptyPrefs.scanAtLaunch = false
        emptyPrefs.scanOnConnect = false
        model.settings = true
        model.closeSettings(emptyPrefs)
        panel.orderFront(nil)
        position()

        timer = Timer.scheduledTimer(withTimeInterval: 0.35, repeats: true) { [self] _ in
            switch step {
            case 0:
                snapPanel("01_idle_empty_unconfigured")
                model.settings = true
                model.closeSettings(base)
                model.online = "media on demo-nas is reachable"
                model.serverFreeBytes = 248_500_000_000
                model.hasServerSpace = true
                model.devices = [
                    dualCam.str("path"): dualCam,
                    longCard.str("path"): longCard,
                    ssdDrive.str("path"): ssdDrive,
                ]
                model.capacities = [
                    dualCam.str("path"): "148.2 GB used of 512 GB · 2 cards",
                    longCard.str("path"): "34.1 GB used of 128 GB",
                    ssdDrive.str("path"): "1.82 TB used of 4 TB",
                ]
                model.screen = .idle
                step = 1
            case 1:
                model.online = "media on demo-nas is reachable"
                model.serverFreeBytes = 248_500_000_000
                model.hasServerSpace = true
                snapPanel("02_idle_messy_devices")
                model.devices.removeAll()
                model.capacities.removeAll()
                model.online = "Can’t reach demo-nas. Check Local Network access and SSH in Settings."
                model.serverFreeBytes = 0
                step = 2
            case 2:
                snapPanel("03_idle_unreachable")
                model.online = "media on demo-nas is reachable"
                model.devices = [dualCam.str("path"): dualCam]
                model.volume = dualCam
                model.doc = [:]
                model.status = ["phase": "Looking for photos and videos"]
                model.screen = .scan
                step = 3
            case 3:
                snapPanel("04_scan_initial")
                model.status = [
                    "phase": "Checking videos on demo-nas",
                    "fraction": 0.64,
                    "file": "Slot 1/PRIVATE/M4ROOT/CLIP/C0942_Sony_FX3_4K60_SLog3_LongClipName_20261225.MP4",
                ]
                step = 4
            case 4:
                snapPanel("05_scan_progress_long_name")
                model.volume = dualCam
                model.devices = [dualCam.str("path"): dualCam]
                model.doc = [
                    "vol": dualCam,
                    "model": "ILCE-7RM6",
                    "groups": messyGroups,
                    "held": [
                        "Slot 1/PRIVATE/M4ROOT/CLIP/C0944.MP4 (check camera XML)",
                        "Slot 2/DCIM/101MSDCF/DSC09999.ARW (empty or linked)",
                        "Slot 2/PRIVATE/M4ROOT/SUB/C0942S03.MP4 (incomplete or unsupported media set)",
                    ],
                ]
                model.pending = [longCard]
                model.serverFreeBytes = 6_500_000_000 // triggers lowServerSpace
                model.selected = .both
                model.screen = .choose
                step = 5
            case 5:
                snapPanel("06_choose_messy_warnings")
                // Expand held + trigger outOfServerSpace + copyOnly
                var co = base
                co.copyOnly = true
                model.settings = true
                model.closeSettings(co)
                model.volume = dualCam
                model.devices = [dualCam.str("path"): dualCam]
                model.doc = [
                    "vol": dualCam,
                    "model": "ILCE-7RM6",
                    "groups": messyGroups,
                    "held": [
                        "Slot 1/PRIVATE/M4ROOT/CLIP/C0944.MP4 (check camera XML)",
                        "Slot 2/DCIM/101MSDCF/DSC09999.ARW (empty or linked)",
                    ],
                ]
                model.serverFreeBytes = 1_200_000_000 // triggers outOfServerSpace
                model.selected = .both
                model.screen = .choose
                mountPanel(Panel(m: model, held: true))
                step = 6
            case 6:
                snapPanel("07_choose_out_of_space_held_expanded")
                model.settings = true
                model.closeSettings(base)
                model.volume = dualCam
                model.devices = [dualCam.str("path"): dualCam]
                model.pending = []
                model.serverFreeBytes = 248_500_000_000
                model.doc = [
                    "vol": dualCam,
                    "model": "ILCE-7RM6",
                    "groups": messyGroups,
                    "photoError": "Could not reach demo-nas. Check Local Network access in System Settings → Privacy & Security, then verify SSH and the library path.",
                    "videoError": "Could not reach demo-nas. Check Local Network access in System Settings → Privacy & Security, then verify SSH and the library path.",
                ]
                model.selected = .both
                model.screen = .choose
                mountPanel(Panel(m: model))
                step = 7
            case 7:
                snapPanel("08_choose_offline_error")
                model.doc = ["vol": dualCam, "model": "ILCE-7RM6", "groups": []]
                model.screen = .choose
                step = 8
            case 8:
                snapPanel("09_choose_empty_scan")
                model.doc = ["vol": dualCam, "model": "ILCE-7RM6", "groups": [messyGroups[0]]]
                model.selected = .videos
                model.screen = .choose
                step = 9
            case 9:
                snapPanel("10_choose_empty_selection")
                model.doc = ["vol": dualCam, "model": "ILCE-7RM6", "groups": messyGroups]
                model.selected = .both
                model.reviewing = true
                model.screen = .choose
                mountPanel(Panel(m: model, expanded: true))
                step = 10
            case 10:
                snapPanel("11_choose_review_expanded_files")
                model.reviewing = false
                var cp = base
                cp.defaultMove = false
                model.settings = true
                model.closeSettings(cp)
                model.volume = dualCam
                model.devices = [dualCam.str("path"): dualCam]
                let allMatched: [J] = [
                    [
                        "kind": "photo", "day": "2026-12-25", "category": "raw",
                        "files": [["rel": "DSC09877.ARW", "sig": [1, 2, 62_100_000], "exists": true, "dest": "sorted/2026-12-25/raw/DSC09877.ARW"]],
                    ],
                ]
                model.doc = ["vol": dualCam, "model": "ILCE-7RM6", "groups": allMatched]
                model.selected = .both
                model.screen = .choose
                mountPanel(Panel(m: model))
                step = 11
            case 11:
                snapPanel("12_choose_all_on_server_copy")
                var binPrefs = base
                binPrefs.binary = true
                model.settings = true
                model.closeSettings(binPrefs)
                model.volume = dualCam
                model.devices = [dualCam.str("path"): dualCam]
                model.doc = ["vol": dualCam, "model": "ILCE-7RM6", "groups": messyGroups]
                model.selected = .both
                model.moving = true
                model.committing = false
                model.pauseRequested = false
                model.progress = [820e6, 790e6, 210e6, 205e6, 215e6, 208e6, 690e6, 212e6, 209e6, 204e6, 211e6, 213e6, 207e6, 210e6]
                model.status = [
                    "phase": "Copying",
                    "fraction": 0.62,
                    "bytes": 2_820_000_000.0,
                    "total": 4_550_000_000.0,
                    "fileIndex": 14,
                    "fileCount": 57,
                    "speed": 210_400_000.0,
                    "eta": 83,
                    "bottleneck": "card",
                    "file": "C0942_Sony_FX3_4K60_SLog3_LongClipName_20261225.MP4",
                    "path": "sorted/2026-12-25/video/",
                ]
                model.screen = .transfer
                mountPanel(Panel(m: model))
                step = 12
            case 12:
                snapPanel("13_transfer_copy_graph_mib")
                mountPanel(Panel(m: model, details: true))
                step = 13
            case 13:
                snapPanel("14_transfer_details_expanded")
                model.pauseRequested = true
                model.status = [
                    "phase": "Paused",
                    "fraction": 0.62,
                    "bytes": 2_820_000_000.0,
                    "total": 4_550_000_000.0,
                    "fileIndex": 14,
                    "fileCount": 57,
                ]
                mountPanel(Panel(m: model))
                step = 14
            case 14:
                snapPanel("15_transfer_paused")
                model.pauseRequested = false
                model.status = [
                    "phase": "Waiting for photo sorting on demo-nas",
                    "fraction": 0.33,
                    "sorted": 14,
                    "sortTotal": 42,
                    "file": "DSC09876_VeryLongShootName_Portrait_HDR.ARW",
                ]
                step = 15
            case 15:
                snapPanel("16_transfer_sorting")
                model.status = [
                    "phase": "Verifying on demo-nas",
                    "fraction": 28.0 / 57.0,
                    "verified": 28,
                    "count": 57,
                    "file": "DSC09876_VeryLongShootName_Portrait_HDR.ARW",
                    "path": "sorted/2026-12-25/raw/",
                ]
                step = 16
            case 16:
                snapPanel("17_transfer_verifying")
                model.status = [
                    "phase": "Rechecking originals",
                    "fraction": 3_200_000_000.0 / 4_550_000_000.0,
                    "bytes": 3_200_000_000.0,
                    "total": 4_550_000_000.0,
                    "speed": 265_000_000.0,
                    "eta": 5,
                    "file": "C0942.MP4",
                ]
                step = 17
            case 17:
                snapPanel("18_transfer_rechecking")
                model.committing = true
                model.status = [
                    "phase": "Removing verified originals",
                    "fraction": 46.0 / 57.0,
                    "removed": 46,
                    "count": 57,
                    "file": "DSC09876.ARW",
                ]
                step = 18
            case 18:
                snapPanel("19_transfer_removing_committing")
                model.committing = false
                model.settings = true
                model.closeSettings(base)
                model.volume = dualCam
                model.devices = [dualCam.str("path"): dualCam]
                model.doc = ["vol": dualCam, "model": "ILCE-7RM6", "groups": messyGroups]
                model.selected = .both
                model.moving = false
                model.ejected = false
                model.ejecting = false
                model.ejectError = ""
                let sampleReceipt = FileManager.default.temporaryDirectory.appendingPathComponent("mc-audit-sample-receipt.jsonl")
                try? "{\"complete\":true}\n".write(to: sampleReceipt, atomically: true, encoding: .utf8)
                model.receipt = sampleReceipt.path
                model.completedHeld = ["Slot 1/PRIVATE/M4ROOT/CLIP/C0944.MP4 (check camera XML)"]
                model.result = [
                    "count": 10, "quickVerified": 2, "new": 8, "existing": 2, "removed": 0,
                    "bytes": 4_550_000_000.0, "elapsed": 38.4, "videos": 2,
                    "folders": ["sorted/2026-12-25/raw", "sorted/2026-12-25/video", "sorted/2026-12-26/jpg"],
                ]
                model.screen = .done
                step = 19
            case 19:
                snapPanel("20_done_copy_full_card")
                model.completedHeld = []
                model.moving = true
                model.ejected = true
                model.ejectError = ""
                model.result = [
                    "count": 10, "new": 8, "existing": 2, "removed": 10,
                    "bytes": 4_550_000_000.0, "elapsed": 41.2, "videos": 2,
                    "folders": ["sorted/2026-12-25/raw", "sorted/2026-12-25/video"],
                ]
                step = 20
            case 20:
                snapPanel("21_done_move_ejected")
                model.ejected = false
                model.ejectError = "Couldn’t confirm ejection. Eject in Finder before disconnecting."
                step = 21
            case 21:
                snapPanel("22_done_eject_error")
                model.ejectError = ""
                model.ejecting = true
                step = 22
            case 22:
                snapPanel("23_done_ejecting")
                model.ejecting = false
                model.detail = "Could not reach demo-nas. Check Local Network access in System Settings → Privacy & Security, then verify SSH and the library path.\nNo originals were removed."
                model.screen = .error
                step = 23
            case 23:
                snapPanel("24_error_disconnected")
                panel.orderOut(nil)
                // Standalone Recent Imports window (synthetic receipts only) + streamlined 4-tab Settings!
                openAuditHistory(prefs: base)
                step = 24
            case 24:
                snapWindow(activeSettingsWin!, "25_window_history")
                openAuditSettings(.general, prefs: base)
                step = 25
            case 25:
                snapWindow(activeSettingsWin!, "26_settings_general")
                var dstPrefs = base
                dstPrefs.library = "/mnt/user/photography/main-library-2026"
                openAuditSettings(.server, prefs: dstPrefs)
                step = 26
            case 26:
                snapWindow(activeSettingsWin!, "27_settings_destination")
                var drvPrefs = base
                let fakeUUID = "12345678-1234-4321-8765-ABCDEF012345"
                drvPrefs.excluded = [fakeUUID]
                drvPrefs.driveNames = [fakeUUID: "Time Machine Backup 8TB"]
                openAuditSettings(.drives, prefs: drvPrefs)
                step = 27
            case 27:
                snapWindow(activeSettingsWin!, "28_settings_drives")
                openAuditSettings(.transfers, prefs: base)
                step = 28
            case 28:
                snapWindow(activeSettingsWin!, "29_settings_transfers")
                openAuditSettings(.transfers, prefs: base, size: NSSize(width: 708, height: 495))
                step = 29
            case 29:
                snapWindow(activeSettingsWin!, "30_settings_transfers_narrow")
                openAuditSettings(.general, prefs: base, readOnly: true)
                step = 30
            case 30:
                snapWindow(activeSettingsWin!, "31_settings_readonly")
                activeSettingsWin?.close()
                print("VISUAL_AUDIT_COMPLETE")
                exit(0)
            default:
                break
            }
        }
    }
"""

swift = swift_src[: swift_src.index(cut_marker)] + harness_body + swift_src[swift_src.index("    func openHistory(") :]
harness_swift = here / "VisualAuditHarness.swift"
harness_swift.write_text(swift)

try:
    subprocess.run(
        [
            "swiftc",
            "-parse-as-library",
            str(harness_swift),
            "Interface.swift",
            "Style.swift",
            "Model.swift",
            "Settings.swift",
            "Preferences.swift",
            "Workflow.swift",
            "-o",
            str(app / "Contents/MacOS/MoveCopy"),
        ],
        cwd=src,
        check=True,
    )
    # Patch engine.py inside Harness.app so it never probes real volumes or runs real SSH.
    eng_script = (src / "engine.py").read_text()
    eng_script = (
        eng_script[: eng_script.index("if __name__")]
        + """
def volume(path, inspect=False):
    raise Problem("Blocked in visual audit harness")
def servercmd():
    raise Problem("Blocked in visual audit harness")
"""
        + eng_script[eng_script.index("if __name__") :]
    )
    (r / "engine.py").write_text(eng_script)
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True)
    # Isolate receipts in a temp MC_SUPPORT_DIR populated with synthetic data only.
    with tempfile.TemporaryDirectory() as sup_dir:
        rec_dir = Path(sup_dir) / "Move & Copy" / "Receipts"
        rec_dir.mkdir(parents=True, exist_ok=True)
        (rec_dir / "2026-12-25_215012_synth01.jsonl").write_text(
            '{"server":"demo-nas","model":"NIKON Z 8","operation":"Move","count":42}\n'
            '{"complete":true,"bytes":2150000000,"elapsed":18}\n'
        )
        (rec_dir / "2026-12-24_181500_synth02.jsonl").write_text(
            '{"server":"backup-nas","model":"ILCE-7M4","operation":"Copy","count":18}\n'
            '{"complete":true,"bytes":980000000,"elapsed":11}\n'
        )
        (rec_dir / "2026-12-23_093045_synth03.jsonl").write_text(
            '{"server":"demo-nas","model":"RICOH GR III","operation":"Copy","count":1}\n'
            '{"complete":false,"bytes":0,"elapsed":0}\n'
        )
        env = dict(os.environ, MC_AUDIT_OUT=str(out_dir), MC_SUPPORT_DIR=sup_dir)
        subprocess.run([str(app / "Contents/MacOS/MoveCopy")], env=env, check=True, timeout=60)
finally:
    harness_swift.unlink(missing_ok=True)
