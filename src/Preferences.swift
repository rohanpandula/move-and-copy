import Foundation

struct Preferences: Equatable {
    var host = ""
    var port = ""
    var library = "/srv/media"
    var inbox = "incoming"
    var sorted = "sorted"
    var clips = "video"
    var excluded = Set<String>()
    var driveNames = [String: String]()
    var media = Mode.both
    var scanAtLaunch = true
    var scanOnConnect = true
    var cameraOnly = false
    var copyOnly = false
    var defaultMove = true
    var confirmMove = false
    var recheckMove = true
    var fastVideoMove = true
    var cardManifest = true
    var sortMinutes = 8
    var graph = true
    var eta = true
    var binary = false
    var prepare = true
    var notifyReady = true
    var telegramDecisions = true
    var checkReplacements = false
    var repairLibrary = true
    var ejectCamera = true
    var sound = false
    var showReceipt = false

    // Preserve the keys used by earlier releases.
    static func load(_ store: UserDefaults = .standard) -> Self {
        var p = Self()
        func read<T>(_ key: String, _ value: inout T) {
            if let saved = store.object(forKey: key) as? T { value = saved }
        }
        read("host", &p.host)
        read("port", &p.port)
        read("library", &p.library)
        read("inbox", &p.inbox)
        read("sorted", &p.sorted)
        read("clips", &p.clips)
        p.excluded = Set(
            (store.string(forKey: "excluded") ?? "").split(separator: ",").map {
                $0.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            })
        read("driveNames", &p.driveNames)
        if let value = store.object(forKey: "media") as? Int {
            p.media = Mode(rawValue: value) ?? .both
        }
        read("scanAtLaunch", &p.scanAtLaunch)
        read("scanOnConnect", &p.scanOnConnect)
        read("cameraOnly", &p.cameraOnly)
        read("copyOnly", &p.copyOnly)
        read("defaultMove", &p.defaultMove)
        read("confirmMove", &p.confirmMove)
        read("recheckMove", &p.recheckMove)
        read("fastVideoMove", &p.fastVideoMove)
        read("cardManifest", &p.cardManifest)
        read("sortMinutes", &p.sortMinutes)
        read("graph", &p.graph)
        read("eta", &p.eta)
        read("binary", &p.binary)
        read("repairLibrary", &p.repairLibrary)
        read("checkReplacements", &p.checkReplacements)
        read("telegramDecisions", &p.telegramDecisions)
        read("prepare", &p.prepare)
        read("notifyReady", &p.notifyReady)
        read("ejectCamera", &p.ejectCamera)
        read("sound", &p.sound)
        read("showReceipt", &p.showReceipt)
        return p
    }

    var identifiers: String { excluded.sorted().joined(separator: ",") }
    var hostName: String {
        host.components(separatedBy: "@").last ?? ""
    }
    var serverName: String {
        let name = hostName
        guard !name.isEmpty else { return "your server" }
        let display = (name == name.lowercased() && name.allSatisfy(\.isLetter))
            ? name.prefix(1).uppercased() + name.dropFirst()
            : name
        return port.isEmpty ? display : display + ":" + port
    }
    var libraryName: String { (library as NSString).lastPathComponent }
    var route: [String] { [host, port, library, inbox, sorted, clips] }

    func save(_ store: UserDefaults = .standard) {
        let fields: J = [
            "host": host, "port": port, "library": library, "inbox": inbox, "sorted": sorted,
            "clips": clips, "excluded": identifiers, "driveNames": driveNames, "media": media.rawValue,
            "scanAtLaunch": scanAtLaunch, "scanOnConnect": scanOnConnect, "cameraOnly": cameraOnly,
            "copyOnly": copyOnly, "defaultMove": defaultMove, "confirmMove": confirmMove, "recheckMove": recheckMove,
            "fastVideoMove": fastVideoMove, "cardManifest": cardManifest,
            "sortMinutes": sortMinutes,
            "repairLibrary": repairLibrary,
            "checkReplacements": checkReplacements,
            "telegramDecisions": telegramDecisions,
            "prepare": prepare, "notifyReady": notifyReady, "ejectCamera": ejectCamera,
            "graph": graph, "eta": eta, "binary": binary, "sound": sound, "showReceipt": showReceipt,
        ]
        for (key, value) in fields { store.set(value, forKey: key) }
        // Remove orphaned keys from the retired catalog packager.
        store.removeObject(forKey: "watchExports")
        for key in store.dictionaryRepresentation().keys where key.hasPrefix("packaged.") {
            store.removeObject(forKey: key)
        }
    }

    var environment: [String: String] {
        [
            "MC_HOST": host, "MC_PORT": port, "MC_LIBRARY": library, "MC_INBOX": inbox,
            "MC_SORTED": sorted, "MC_CLIPS": clips, "MC_EXCLUDED": identifiers,
            "MC_SORT_MINUTES": String(sortMinutes), "MC_CAMERA_ONLY": cameraOnly ? "1" : "0",
            "MC_COPY_ONLY": copyOnly ? "1" : "0", "MC_RECHECK_MOVE": recheckMove ? "1" : "0",
            "MC_FAST_VIDEO_MOVE": fastVideoMove ? "1" : "0",
            "MC_CARD_MANIFEST": cardManifest ? "1" : "0",
        ]
    }

    var normalized: Self {
        var p = self
        for key in [\Self.host, \.port, \.library, \.inbox, \.sorted, \.clips] {
            p[keyPath: key] = self[keyPath: key].trimmingCharacters(in: .whitespacesAndNewlines)
        }
        while p.library.hasSuffix("/") && p.library.count > 1 { p.library.removeLast() }
        return p
    }

    var problem: String? {
        guard
            host.range(
                of: #"^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*$"#,
                options: .regularExpression) != nil
        else { return "Enter an SSH alias or user@host in Server." }
        guard
            port.isEmpty
                || (port.range(of: #"^[0-9]{1,5}$"#, options: .regularExpression) != nil
                    && (1...65535).contains(Int(port) ?? 0))
        else { return "Enter a port from 1 to 65535 in Server." }
        guard library.hasPrefix("/"), !libraryName.isEmpty, libraryName != "/",
            !(library as NSString).pathComponents.contains(where: { $0 == ".." || $0 == "." }),
            library.rangeOfCharacter(from: .controlCharacters) == nil
        else { return "Enter the full server path to your library in Server." }
        for name in [inbox, sorted, clips] {
            guard !name.isEmpty, !name.hasPrefix("."), name.utf8.count <= 255,
                name.rangeOfCharacter(from: CharacterSet(charactersIn: "/\\:").union(.controlCharacters))
                    == nil
            else { return "In Folders, use one visible folder name per field without slashes or colons." }
        }
        guard Set([inbox.lowercased(), sorted.lowercased(), "quarantine"]).count == 3,
            !["raw", "jpg", "heif"].contains(clips.lowercased())
        else {
            return
                "Check Folders. Use separate inbox, sorted and quarantine folders. Reserve raw, jpg and heif for photos."
        }
        guard excluded.allSatisfy({ UUID(uuidString: $0) != nil }) else {
            return "Remove invalid IDs in Drives."
        }
        guard (1...120).contains(sortMinutes) else {
            return "Choose a sorter wait of 1 to 120 minutes."
        }
        return nil
    }
}
