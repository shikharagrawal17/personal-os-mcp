import AppKit
import Foundation
import CryptoKit

struct ContinuityConfig: Codable {
    var url: String
    var token: String
    var device_id: String
    var device_name: String
    var auto_open_handoff: Bool?
}

func loadContinuityConfig() -> ContinuityConfig {
    let home = FileManager.default.homeDirectoryForCurrentUser
    let cfgUrl = home.appendingPathComponent(".config/shikharos/config.json")
    let hostName = Host.current().localizedName ?? "Mac"
    let defaultId = "mac-" + hostName.lowercased().replacingOccurrences(of: "[^a-z0-9_-]+", with: "-", options: .regularExpression)
    var cfg = ContinuityConfig(
        url: ProcessInfo.processInfo.environment["SHIKHAROS_URL"] ?? "https://personal-os-mcp-u6lw.onrender.com",
        token: ProcessInfo.processInfo.environment["DEVICE_BEARER_TOKEN"] ?? "",
        device_id: defaultId,
        device_name: hostName,
        auto_open_handoff: false
    )
    if let data = try? Data(contentsOf: cfgUrl),
       let parsed = try? JSONDecoder().decode(ContinuityConfig.self, from: data) {
        cfg = parsed
    }
    cfg.url = cfg.url.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
    return cfg
}

func saveContinuityConfig(_ cfg: ContinuityConfig) {
    let home = FileManager.default.homeDirectoryForCurrentUser
    let dirUrl = home.appendingPathComponent(".config/shikharos")
    let cfgUrl = dirUrl.appendingPathComponent("config.json")
    try? FileManager.default.createDirectory(at: dirUrl, withIntermediateDirectories: true)
    let enc = JSONEncoder()
    enc.outputFormatting = .prettyPrinted
    if let data = try? enc.encode(cfg) {
        try? data.write(to: cfgUrl)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: cfgUrl.path)
    }
}

func sha256Hex(_ text: String) -> String {
    let digest = SHA256.hash(data: Data(text.utf8))
    return digest.map { String(format: "%02x", $0) }.joined()
}

final class ShikharOSMenuApp: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var cfg = loadContinuityConfig()
    private var autoSyncClipboard = true
    private var lastClipHash = ""
    private var lastClipboardText = ""
    private var devices: [[String: Any]] = []
    private var handoffs: [[String: Any]] = []
    private var syncTimer: Timer?
    private var clipTimer: Timer?

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "❖ OS"
        statusItem.button?.toolTip = "ShikharOS Continuity"

        if let cur = NSPasteboard.general.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines), !cur.isEmpty {
            lastClipHash = sha256Hex(cur)
        }

        rebuildMenu()
        sendHeartbeat()
        refreshState()

        clipTimer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in
            self?.checkLocalClipboard()
        }
        syncTimer = Timer.scheduledTimer(withTimeInterval: 6.0, repeats: true) { [weak self] _ in
            self?.refreshState()
        }
        Timer.scheduledTimer(withTimeInterval: 60.0, repeats: true) { [weak self] _ in
            self?.sendHeartbeat()
        }
    }

    private func request(_ path: String, method: String = "GET", body: [String: Any]? = nil, completion: ((Any?) -> Void)? = nil) {
        guard !cfg.token.isEmpty, let url = URL(string: "\(cfg.url)\(path)") else {
            completion?(nil)
            return
        }
        var req = URLRequest(url: url, timeoutInterval: 15)
        req.httpMethod = method
        req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let body = body {
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        URLSession.shared.dataTask(with: req) { data, _, _ in
            guard let data = data else { completion?(nil); return }
            let json = try? JSONSerialization.jsonObject(with: data)
            DispatchQueue.main.async { completion?(json) }
        }.resume()
    }

    private func sendHeartbeat() {
        request("/v1/device/continuity/heartbeat", method: "POST", body: [
            "device_id": cfg.device_id,
            "name": cfg.device_name,
            "platform": "mac",
            "active_app": NSWorkspace.shared.frontmostApplication?.localizedName ?? "",
            "capabilities": "clipboard,handoff,menubar"
        ])
    }

    private func refreshState() {
        request("/v1/device/continuity/state?device_id=\(cfg.device_id)") { [weak self] json in
            guard let self = self, let dict = json as? [String: Any] else { return }
            self.devices = dict["devices"] as? [[String: Any]] ?? []
            self.handoffs = dict["handoffs"] as? [[String: Any]] ?? []
            if let clip = dict["latest_clipboard"] as? [String: Any],
               let content = clip["content"] as? String {
                self.lastClipboardText = content
                let srcId = clip["source_device_id"] as? String ?? ""
                let h = sha256Hex(content)
                if self.autoSyncClipboard && srcId != self.cfg.device_id && h != self.lastClipHash {
                    self.lastClipHash = h
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(content, forType: .string)
                }
            }
            self.rebuildMenu()
        }
    }

    private func checkLocalClipboard() {
        guard autoSyncClipboard, !cfg.token.isEmpty else { return }
        guard let cur = NSPasteboard.general.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !cur.isEmpty, cur.count <= 20000 else { return }
        let h = sha256Hex(cur)
        guard h != lastClipHash else { return }
        lastClipHash = h
        request("/v1/device/continuity/clipboard", method: "POST", body: [
            "content": cur,
            "source_device_id": cfg.device_id,
            "source_device_name": cfg.device_name,
            "source_platform": "mac"
        ]) { [weak self] _ in
            self?.lastClipboardText = cur
            self?.rebuildMenu()
        }
    }

    @objc private func toggleClipboardSync() {
        autoSyncClipboard.toggle()
        rebuildMenu()
    }

    @objc private func copyLatestRemote() {
        guard !lastClipboardText.isEmpty else { return }
        lastClipHash = sha256Hex(lastClipboardText)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(lastClipboardText, forType: .string)
    }

    @objc private func handoffClipboard() {
        guard let cur = NSPasteboard.general.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines), !cur.isEmpty else { return }
        let isUrl = cur.hasPrefix("http://") || cur.hasPrefix("https://")
        request("/v1/device/continuity/handoffs", method: "POST", body: [
            "title": String(cur.prefix(120)),
            "url": isUrl ? cur : "",
            "text": isUrl ? "" : cur,
            "source_device_id": cfg.device_id,
            "source_device_name": cfg.device_name
        ]) { [weak self] _ in self?.refreshState() }
    }

    @objc private func openHandoffItem(_ sender: NSMenuItem) {
        guard let item = sender.representedObject as? [String: Any],
              let id = item["id"] as? Int else { return }
        if let urlStr = item["url"] as? String, !urlStr.isEmpty, let u = URL(string: urlStr) {
            NSWorkspace.shared.open(u)
        } else if let text = item["text"] as? String, !text.isEmpty {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }
        request("/v1/device/continuity/handoffs/\(id)", method: "PATCH", body: ["status": "opened"]) { [weak self] _ in
            self?.refreshState()
        }
    }

    @objc private func pingDeviceItem(_ sender: NSMenuItem) {
        guard let did = sender.representedObject as? String else { return }
        request("/v1/device/continuity/ping", method: "POST", body: [
            "target_device_id": did,
            "message": "Ping from \(cfg.device_name)",
            "source_device_name": cfg.device_name
        ])
    }

    @objc private func openWebDashboard() {
        if let u = URL(string: cfg.url) { NSWorkspace.shared.open(u) }
    }

    @objc private func syncNow() {
        cfg = loadContinuityConfig()
        sendHeartbeat()
        refreshState()
    }

    @objc private func configureConnection() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "ShikharOS Continuity Setup"
        alert.informativeText = "Enter your HTTPS server URL, Mac name, and DEVICE_BEARER_TOKEN."
        alert.addButton(withTitle: "Save & Sync")
        alert.addButton(withTitle: "Cancel")

        let stack = NSStackView(frame: NSRect(x: 0, y: 0, width: 320, height: 84))
        stack.orientation = .vertical
        stack.spacing = 6

        let urlField = NSTextField(string: cfg.url)
        urlField.placeholderString = "https://personal-os-mcp-u6lw.onrender.com"
        let nameField = NSTextField(string: cfg.device_name)
        nameField.placeholderString = "MacBook Air"
        let tokField = NSSecureTextField(string: cfg.token)
        tokField.placeholderString = "DEVICE_BEARER_TOKEN"

        stack.addArrangedSubview(urlField)
        stack.addArrangedSubview(nameField)
        stack.addArrangedSubview(tokField)
        alert.accessoryView = stack

        if alert.runModal() == .alertFirstButtonReturn {
            cfg.url = urlField.stringValue.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
            if cfg.url.isEmpty { cfg.url = "https://personal-os-mcp-u6lw.onrender.com" }
            let nm = nameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if !nm.isEmpty { cfg.device_name = nm }
            cfg.token = tokField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            saveContinuityConfig(cfg)
            sendHeartbeat()
            refreshState()
        }
    }

    @objc private func quitApp() { NSApp.terminate(nil) }

    private func rebuildMenu() {
        let menu = NSMenu()
        let header = NSMenuItem(title: cfg.token.isEmpty ? "ShikharOS · Configure token first" : "ShikharOS Continuity · \(devices.count) device(s)", action: nil, keyEquivalent: "")
        header.isEnabled = false
        menu.addItem(header)
        menu.addItem(.separator())

        let clipPreview = lastClipboardText.isEmpty ? "(empty)" : String(lastClipboardText.replacingOccurrences(of: "\n", with: " ").prefix(42))
        let copyItem = NSMenuItem(title: "Clipboard: \(clipPreview)", action: #selector(copyLatestRemote), keyEquivalent: "c")
        copyItem.target = self
        menu.addItem(copyItem)

        let autoItem = NSMenuItem(title: "Auto-Sync Mac Clipboard", action: #selector(toggleClipboardSync), keyEquivalent: "")
        autoItem.target = self
        autoItem.state = autoSyncClipboard ? .on : .off
        menu.addItem(autoItem)

        let sendHo = NSMenuItem(title: "Send Clipboard via Handoff ↗", action: #selector(handoffClipboard), keyEquivalent: "h")
        sendHo.target = self
        menu.addItem(sendHo)

        menu.addItem(.separator())
        let hoHeader = NSMenuItem(title: "Pending Handoffs (\(handoffs.count))", action: nil, keyEquivalent: "")
        hoHeader.isEnabled = false
        menu.addItem(hoHeader)
        if handoffs.isEmpty {
            let empty = NSMenuItem(title: "  None pending", action: nil, keyEquivalent: "")
            empty.isEnabled = false
            menu.addItem(empty)
        } else {
            for h in handoffs.prefix(5) {
                let title = (h["title"] as? String ?? "Handoff").prefix(44)
                let src = h["source_device_name"] as? String ?? "Device"
                let it = NSMenuItem(title: "  ↗ \(title) (\(src))", action: #selector(openHandoffItem(_:)), keyEquivalent: "")
                it.representedObject = h
                it.target = self
                menu.addItem(it)
            }
        }

        menu.addItem(.separator())
        let devHeader = NSMenuItem(title: "Connected Devices", action: nil, keyEquivalent: "")
        devHeader.isEnabled = false
        menu.addItem(devHeader)
        for d in devices.prefix(6) {
            let name = d["name"] as? String ?? "Device"
            let plat = d["platform"] as? String ?? ""
            let st = d["status"] as? String ?? ""
            let batt = (d["battery_level"] as? Int).map { " · \($0)%" } ?? ""
            let dot = st == "online" ? "●" : "○"
            let it = NSMenuItem(title: "  \(dot) \(name) [\(plat)\(batt)] — Ping", action: #selector(pingDeviceItem(_:)), keyEquivalent: "")
            it.representedObject = d["device_id"] as? String ?? ""
            it.target = self
            menu.addItem(it)
        }

        menu.addItem(.separator())
        let web = NSMenuItem(title: "Open Web Dashboard ↗", action: #selector(openWebDashboard), keyEquivalent: "o")
        web.target = self
        menu.addItem(web)
        let setup = NSMenuItem(title: "Configure Server & Token...", action: #selector(configureConnection), keyEquivalent: ",")
        setup.target = self
        menu.addItem(setup)
        let ref = NSMenuItem(title: "Sync Now", action: #selector(syncNow), keyEquivalent: "r")
        ref.target = self
        menu.addItem(ref)
        let quit = NSMenuItem(title: "Quit ShikharOS Menu", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)

        statusItem.menu = menu
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = ShikharOSMenuApp()
app.delegate = delegate
app.run()
