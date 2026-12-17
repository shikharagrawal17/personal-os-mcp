import AppKit
import Foundation

struct ShikharOSConfig: Codable {
    var url: String
    var token: String
    var device_id: String
    var device_name: String
    var auto_open_handoff: Bool?
}

enum ShikharOSClient {
    static let defaultURL = "https://personal-os-mcp-u6lw.onrender.com"

    static func isOK(_ code: Int) -> Bool { (200...299).contains(code) }

    static func loadConfig() -> ShikharOSConfig {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let cfgUrl = home.appendingPathComponent(".config/shikharos/config.json")
        let hostName = Host.current().localizedName ?? "Mac"
        let defaultId = "mac-" + hostName.lowercased().replacingOccurrences(of: "[^a-z0-9_-]+", with: "-", options: .regularExpression)
        var cfg = ShikharOSConfig(
            url: ProcessInfo.processInfo.environment["SHIKHAROS_URL"] ?? defaultURL,
            token: ProcessInfo.processInfo.environment["DEVICE_BEARER_TOKEN"] ?? "",
            device_id: defaultId,
            device_name: hostName,
            auto_open_handoff: false
        )
        if let data = try? Data(contentsOf: cfgUrl),
           let parsed = try? JSONDecoder().decode(ShikharOSConfig.self, from: data) {
            cfg = parsed
        }
        cfg.url = cfg.url.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
        return cfg
    }

    static func request(
        _ path: String,
        method: String = "GET",
        body: [String: Any]? = nil,
        completion: @escaping (Int, Any?) -> Void
    ) {
        let cfg = loadConfig()
        guard !cfg.token.isEmpty, let url = URL(string: "\(cfg.url)\(path)") else {
            DispatchQueue.main.async { completion(0, ["error": "Missing DEVICE_BEARER_TOKEN in ~/.config/shikharos/config.json"]) }
            return
        }
        var req = URLRequest(url: url, timeoutInterval: 20)
        req.httpMethod = method
        req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let body = body {
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        URLSession.shared.dataTask(with: req) { data, resp, _ in
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let json = data.flatMap { try? JSONSerialization.jsonObject(with: $0) }
            DispatchQueue.main.async { completion(code, json) }
        }.resume()
    }

    static func notify(title: String, body: String, sound: String = "Glass") {
        let t = title.replacingOccurrences(of: "\"", with: "'").prefix(100)
        let b = body.replacingOccurrences(of: "\"", with: "'").replacingOccurrences(of: "\n", with: " ").prefix(180)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        proc.arguments = ["-e", "display notification \"\(b)\" with title \"\(t)\" sound name \"\(sound)\""]
        try? proc.run()
    }

    static func activeBrowserTab() -> (String, String)? {
        let frontName = NSWorkspace.shared.frontmostApplication?.localizedName ?? ""
        let candidates: [(String, String)] = [
            ("Google Chrome", "tell application \"Google Chrome\" to return (title of active tab of front window) & \"\\n\" & (URL of active tab of front window)"),
            ("Safari", "tell application \"Safari\" to return (name of current tab of front window) & \"\\n\" & (URL of current tab of front window)"),
            ("Arc", "tell application \"Arc\" to return (title of active tab of front window) & \"\\n\" & (URL of active tab of front window)")
        ].sorted { a, _ in frontName.localizedCaseInsensitiveContains(a.0) }

        for (appName, script) in candidates {
            let isRunning = NSWorkspace.shared.runningApplications.contains { ($0.localizedName ?? "").localizedCaseInsensitiveContains(appName) }
            if !isRunning { continue }
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
            proc.arguments = ["-e", script]
            let pipe = Pipe()
            proc.standardOutput = pipe
            do {
                try proc.run()
                proc.waitUntilExit()
                let out = (String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let parts = out.split(separator: "\n", maxSplits: 1).map(String.init)
                if parts.count == 2 && parts[1].hasPrefix("http") {
                    return (parts[0], parts[1])
                }
            } catch {}
        }
        return nil
    }
}
