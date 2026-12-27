import sys
import shutil
import subprocess
from pathlib import Path

from run import Tests

here = Path(__file__).resolve().parent
src = here.parent / "src"
app = here.parent / "Harness.app"
shutil.copytree(here.parent / "Move & Copy.app", app, dirs_exist_ok=True)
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
swift = (src / "App.swift").read_text()
swift = (
    swift[: swift.index("        if model.configured && Agent.dependencies")]
    + """
        var step=0
        func snap(_ file:String) {
            let view = self.panel.contentView ?? self.host!
            view.layoutSubtreeIfNeeded()
            let fit = ceil(self.host.fittingSize.height)
            print(file,self.host.fittingSize,self.host.frame, self.panel.frame)
            precondition(abs(self.panel.frame.height - fit) <= 1, "\\(file) height mismatch: panel=\\(self.panel.frame.height) fit=\\(fit)")
            if let image=view.bitmapImageRepForCachingDisplay(in:view.bounds) {
                view.cacheDisplay(in:view.bounds,to:image)
                try! image.representation(using:.png,properties:[:])!.write(to:URL(fileURLWithPath:file+".png"))
            }
        }
        let store = UserDefaults.standard
        store.removePersistentDomain(forName: Bundle.main.bundleIdentifier!)
        var fixture = Preferences()
        precondition(fixture.serverName == "your server")
        precondition(!fixture.checkReplacements && fixture.repairLibrary && fixture.telegramDecisions)
        var checks = fixture
        checks.checkReplacements = true
        checks.repairLibrary = false
        checks.telegramDecisions = false
        checks.save(store)
        let savedChecks = Preferences.load(store)
        precondition(savedChecks.checkReplacements && !savedChecks.repairLibrary && !savedChecks.telegramDecisions)
        fixture.save(store)
        fixture.host = "demo-nas"
        precondition(fixture.serverName == "demo-nas")
        var alternate = fixture
        alternate.host = "tester@media.example"
        alternate.port = "2222"
        precondition(alternate.serverName == "media.example:2222")
        precondition(alternate.environment["MC_HOST"] == "tester@media.example")
        fixture.scanAtLaunch = false
        alternate.scanAtLaunch = false
        model.settings = true
        model.closeSettings(alternate)
        precondition(model.connectionStatus.contains("media.example:2222"))
        model.settings = true
        model.closeSettings(fixture)
        precondition(model.connectionStatus.contains("demo-nas"))
        precondition(!model.connectionStatus.contains("media.example"))
        let key = UUID().uuidString
        let drive = ExternalDrive(id:"sample", name:"Test SSD",block:[key],related:[key])
        var edited = fixture
        drive.setIgnored(true, in: &edited)
        precondition(edited.excluded.contains(key) && edited.driveNames[key] == "Test SSD")
        drive.setIgnored(false, in: &edited)
        precondition(edited == fixture)
        edited.port = "99999"
        precondition(edited.problem != nil)
        edited = fixture
        edited.inbox = "../"
        precondition(edited.problem != nil)
        edited.inbox = "Sorted"
        precondition(edited.problem != nil)
        model.devices["fixture"]=[:]
        show()
        timer=Timer.scheduledTimer(withTimeInterval:0.45,repeats:true){[self] _ in
            if self.layoutScheduled { return }
            switch step {
            case 0:
                snap("idle"); openSettings(); step=1
            case 1:
                let view = settingsWindow!.contentView!
                view.layoutSubtreeIfNeeded()
                let image = view.bitmapImageRepForCachingDisplay(in:view.bounds)!
                view.cacheDisplay(in:view.bounds,to:image)
                try! image.representation(using:.png,properties:[:])!.write(to:URL(fileURLWithPath:"settings.png"))
                settingsWindow?.close()
                precondition(!model.settings && model.prefs == fixture)
                model.devices.removeAll()
                let v=try! JSONSerialization.jsonObject(with:Data(contentsOf:Bundle.main.url(forResource:"fake",withExtension:"json")!)) as! J
                model.devices[v.str("path")]=v
                model.scan(v);step=2
            case 2:
                if model.screen == .choose {
                    snap("connect")
                    var change = fixture
                    change.copyOnly = true
                    change.media = .videos
                    change.eta = false
                    change.binary = true
                    model.settings = true
                    model.closeSettings(change)
                    precondition(Preferences.load() == change && model.selected == .videos)
                    model.begin(true)
                    precondition(model.screen == .choose && model.reviews.count == 1)
                    model.settings = true
                    model.closeSettings(nil)
                    precondition(model.prefs == change)
                    model.settings = true
                    model.closeSettings(fixture)
                    model.selected = .videos
                    model.begin(false);step=3
                }
            case 3:
                if model.screen == .done {
                    snap("copied")
                    precondition(model.result.num("removed")==0 && model.otherMedia == .photos)
                    let v = model.volume
                    model.reset()
                    model.review(v)
                    precondition(model.screen == .choose && model.selected == .photos)
                    precondition(model.movies.first!.files.allSatisfy { $0.flag("exists") })
                    model.selected = .videos
                    step=4
                }
            case 4:
                if model.screen == .choose {snap("already");model.begin(true);step=5}
            case 5:
                if model.screen == .done {
                    snap("moved");print(model.result)
                    precondition(model.result.num("removed")==3 && model.result.num("new")==0)
                    model.review(model.volume, choice: model.otherMedia)
                    precondition(model.screen == .choose && model.movies.isEmpty && model.pics.count==1 && model.selected == .photos)
                    step=6
                }
            case 6:
                snap("remaining")
                let v = model.volume
                model.reset()
                model.review(v)
                precondition(model.screen == .choose && model.selected == .photos)
                model.begin(true);step=7
            case 7:
                if model.screen == .done {
                    precondition(model.result.num("removed")==1 && model.groups.isEmpty)
                    let path=model.volume.str("path")
                    precondition(model.reviews[path] == nil)
                    model.unmount(path)
                    precondition(model.reviews[path] == nil)
                    var towerPrefs = fixture
                    towerPrefs.host = "root@tower"
                    towerPrefs.scanAtLaunch = false
                    towerPrefs.scanOnConnect = false
                    model.settings = true
                    model.closeSettings(towerPrefs)
                    model.volume = ["camera": "ILCE-7CR", "name": "Untitled", "writable": true]
                    model.status = ["phase": "Looking for photos and videos"]
                    model.screen = .scan
                    show()
                    step=8
                }
            case 8:
                snap("scan_initial")
                // Mutate scan in place while panel is already visible (no show() call!)
                model.status = ["phase": "Checking photos", "fraction": 1.0, "file": "DSC01275.ARW"]
                step=9
            case 9:
                snap("scan_progress")
                // Transition through choose -> transfer (no graph) -> transfer (with graph) without calling show()
                model.doc = ["groups": [["kind": "photo", "day": "2026-12-25", "category": "raw", "files": [["rel": "DSC01275.ARW", "sig": [1,1,30000000]]]], ["kind": "video", "day": "2026-12-25", "category": "video", "files": [["rel": "C0001.MP4", "sig": [1,1,100000000]]]]]]
                model.selected = .both
                model.screen = .choose
                step=10
            case 10:
                snap("choose_before_transfer")
                model.moving = true
                model.progress = []
                model.status = ["phase": "Copying"]
                model.screen = .transfer
                step=11
            case 11:
                snap("transfer_no_graph")
                model.progress = [142e6, 138e6, 42e6, 41e6, 43e6, 41.5e6, 128e6, 42e6, 41e6, 40.5e6, 41.3e6, 41.2e6, 41.4e6, 41.3e6]
                model.status = ["phase": "Copying", "fraction": 0.96, "bytes": 5_260_000_000.0, "total": 5_500_000_000.0, "fileIndex": 57, "fileCount": 57, "speed": 41_300_000.0, "eta": 5, "bottleneck": "card"]
                step=12
            case 12:
                snap("transfer_move")
                // Regression assertions for hasFutureDate(chosen), unmount on choose/error, ReceiptSummary formatting.
                model.doc = ["groups": [
                    ["kind": "photo", "day": "2026-12-25", "category": "raw", "files": [["rel": "A.ARW", "sig": [1,1,1000]]]],
                    ["kind": "video", "day": "2099-01-01", "category": "video", "files": [["rel": "B.MP4", "sig": [1,2,2000]]]],
                ]]
                model.selected = .photos
                precondition(!model.hasFutureDate, "hasFutureDate must ignore unselected video")
                model.selected = .videos
                precondition(model.hasFutureDate, "hasFutureDate must flag selected future video")
                model.volume = ["path": "/tmp/fake-unmount", "name": "Fake", "writable": true]
                model.screen = .choose
                model.unmount("/tmp/fake-unmount")
                precondition(model.screen == .idle, "unmount on choose must return cleanly to idle")
                model.volume = ["path": "/tmp/fake-err", "name": "Fake", "writable": true]
                model.detail = "Original error"
                model.screen = .error
                model.unmount("/tmp/fake-err")
                precondition(model.screen == .error && model.detail == "Original error", "unmount on error must preserve original detail")
                // Unmount from choose while editable Settings is open must NOT clear model.settings.
                model.volume = ["path": "/tmp/fake-settings", "name": "Fake", "writable": true]
                model.screen = .choose
                model.settings = true
                model.unmount("/tmp/fake-settings")
                precondition(model.settings && model.screen == .idle, "unmount while Settings open must preserve Settings session")
                model.settings = false
                // Zero serverFreeBytes with hasServerSpace=true must trigger outOfServerSpace and disable available.
                model.serverFreeBytes = 0
                model.hasServerSpace = true
                model.doc = ["groups": [["kind": "photo", "day": "2026-12-25", "category": "raw", "files": [["rel": "A.ARW", "sig": [1,1,1000]]]]]]
                model.selected = .photos
                precondition(model.outOfServerSpace, "0 bytes free must trigger outOfServerSpace")
                precondition(!model.available, "outOfServerSpace must disable import availability")
                // Huge malformed numeric fields (including Double(Int.max) rounding boundary) must not trap.
                let huge: J = ["count": NSNumber(value: 1e30)]
                let boundary: J = ["count": NSNumber(value: Int64.max)]
                precondition(huge.int("count") == 0, "huge double must safely clamp to 0")
                precondition(boundary.int("count") == Int.max, "exact Int64.max must succeed without trapping")
                precondition(alternate.hostName == "media.example", "hostName must exclude port")
                // Real ReceiptSummary instantiation test (active vs incomplete vs complete with server).
                let recTmp = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("2026-12-26_120000_testrec.jsonl")
                let recContent = #"{"server":"Tower","model":"ILCE-7RM6","operation":"Move","count":1}"# + String(UnicodeScalar(10)) + #"{"complete":true,"bytes":1000,"elapsed":10}"# + String(UnicodeScalar(10))
                try! recContent.write(to: recTmp, atomically: true, encoding: .utf8)
                let summary = ReceiptSummary(recTmp)
                precondition(summary.summaryLine.contains("Tower") && summary.summaryLine.contains("1 file"), "ReceiptSummary must include server and singular count: \\(summary.summaryLine)")
                try? FileManager.default.removeItem(at: recTmp)
                // Media selection persists across review reopen.
                let cardKey = "/tmp/fake-sel"
                model.devices[cardKey] = ["path": cardKey, "name": "Card", "card": true, "writable": true]
                model.volume = model.devices[cardKey]!
                model.doc = ["groups": [
                    ["kind": "photo", "day": "2026-12-25", "category": "raw", "files": [["rel": "A.ARW", "sig": [1,1,1000]]]],
                    ["kind": "video", "day": "2026-12-25", "category": "video", "files": [["rel": "B.MP4", "sig": [1,2,2000]]]],
                ]]
                model.screen = .choose
                model.selected = .videos
                model.receive(["event": "scan", "doc": model.doc])
                model.selected = .videos
                model.review(model.devices[cardKey]!)
                precondition(model.selected == .videos, "explicit selection must survive reopening cached review")
                // stopTransfer sets stoppedByUser and shows error with recovery text.
                model.screen = .transfer
                model.committing = false
                model.stopTransfer()
                precondition(model.screen == .error && model.stoppedByUser && model.detail.contains("Originals were kept"), "stopTransfer must report explicit stopped state")
                print("Copy, reopen, move videos, review photos, move photos and unmount passed")
                exit(0)
            default: break
            }
            if step <= 7 && model.screen == .error {print(model.detail);exit(1)}
        }
    }
"""
    + swift[swift.index("    func openHistory(") :]
)
(here / "Harness.swift").write_text(swift)
subprocess.run(
    [
        "swiftc",
        "-parse-as-library",
        str(here / "Harness.swift"),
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
t = Tests()
t.setUp()
t.preexisting()
try:
    import json

    (r / "fake.json").write_text(json.dumps(t.v))
    script = (src / "engine.py").read_text()
    script = (
        script[: script.index("if __name__")]
        + f"""
def servercmd():return [{sys.executable!r},'-I','-B','-c', 'import os,runpy;os.chdir('+repr({str(t.remote)!r})+');runpy.run_path('+repr(str(HERE/'library.py'))+',run_name="__main__")']
def volume(path, inspect=False):
    require(path=={t.v["path"]!r},'Not the disposable test volume')
    return {t.v!r}
def logpath():return Path({str(t.base)!r})/uuid.uuid4().hex
"""
        + script[script.index("if __name__") :]
    )
    (r / "engine.py").write_text(script)
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True)
    import os, tempfile

    with tempfile.TemporaryDirectory() as sup_dir:
        env = dict(os.environ, MC_SUPPORT_DIR=sup_dir)
        subprocess.run([str(app / "Contents/MacOS/MoveCopy")], cwd=here, env=env, check=True, timeout=20)
finally:
    t.doCleanups()
