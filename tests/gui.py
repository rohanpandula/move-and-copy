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
            self.position()
            let view = self.panel.contentView ?? self.host!
            view.layoutSubtreeIfNeeded()
            print(file,self.host.fittingSize,self.host.frame, self.panel.frame)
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
                    model.unmount(path)
                    precondition(model.reviews[path] == nil)
                    model.volume = ["camera": "ILCE-7CR", "name": "Untitled", "writable": true]
                    model.status = ["phase": "Checking photos", "fraction": 1.0, "file": "DSC01275.ARW"]
                    model.screen = .scan
                    show()
                    step=8
                }
            case 8:
                snap("scan_progress")
                model.screen = .idle
                var towerPrefs = fixture
                towerPrefs.host = "root@tower"
                model.settings = true
                model.closeSettings(towerPrefs)
                model.volume = ["camera": "ILCE-7CR", "name": "Untitled", "writable": true]
                model.doc = ["groups": [["kind": "photo", "files": [["rel": "DSC01275.ARW"]]], ["kind": "video", "files": [["rel": "C0001.MP4"]]]]]
                model.selected = .both
                model.moving = true
                model.progress = [142e6, 138e6, 42e6, 41e6, 43e6, 41.5e6, 128e6, 42e6, 41e6, 40.5e6, 41.3e6, 41.2e6, 41.4e6, 41.3e6]
                model.status = ["phase": "Copying", "fraction": 0.96, "bytes": 5_260_000_000.0, "total": 5_500_000_000.0, "fileIndex": 57, "fileCount": 57, "speed": 41_300_000.0, "eta": 5, "bottleneck": "card"]
                model.screen = .transfer
                show()
                step=9
            case 9:
                snap("transfer_move")
                print("Copy, reopen, move videos, review photos, move photos and unmount passed")
                exit(0)
            default: break
            }
            if model.screen == .error {print(model.detail);exit(1)}
        }
    }
"""
    + swift[swift.index("    func openSettings()") :]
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
        "Laptop.swift",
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
    subprocess.run([str(app / "Contents/MacOS/MoveCopy")], cwd=here, check=True, timeout=20)
finally:
    t.doCleanups()
