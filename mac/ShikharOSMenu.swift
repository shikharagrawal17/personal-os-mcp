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

func readMacBattery() -> (Int?, Bool?) {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/pmset")
    proc.arguments = ["-g", "batt"]
    let pipe = Pipe()
    proc.standardOutput = pipe
    do {
        try proc.run()
        proc.waitUntilExit()
        let out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        let regex = try NSRegularExpression(pattern: #"(\d{1,3})%;\s*([^;]+);"#)
        if let m = regex.firstMatch(in: out, range: NSRange(out.startIndex..., in: out)),
           let pctRange = Range(m.range(at: 1), in: out),
           let stateRange = Range(m.range(at: 2), in: out),
           let pct = Int(out[pctRange]) {
            let st = out[stateRange].lowercased()
            let charging = st.contains("charging") || st.contains("ac attached") || st.contains("charged")
            return (pct, charging)
        }
    } catch {}
    return (nil, nil)
}

func activeBrowserTab() -> (String, String)? {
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

func postMacNotification(title: String, body: String, sound: String = "Glass") {
    let t = title.replacingOccurrences(of: "\"", with: "'").prefix(100)
    let b = body.replacingOccurrences(of: "\"", with: "'").replacingOccurrences(of: "\n", with: " ").prefix(180)
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    proc.arguments = ["-e", "display notification \"\(b)\" with title \"\(t)\" sound name \"\(sound)\""]
    try? proc.run()
}

final class ShikharOSMenuApp: NSObject, NSApplicationDelegate, URLSessionDataDelegate {
    private var statusItem: NSStatusItem!
    private var cfg = loadContinuityConfig()
    private var autoSyncClipboard = true
    private var lastChangeCount = NSPasteboard.general.changeCount
    private var lastClipHash = ""
    private var lastClipboardText = ""
    private var devices: [[String: Any]] = []
    private var handoffs: [[String: Any]] = []
    private var drops: [[String: Any]] = []
    private var notifications: [[String: Any]] = []
    private var counts: [String: Any] = [:]

    private var sseSession: URLSession?
    private var sseTask: URLSessionDataTask?
    private var sseBuffer = ""
    private var sseConnected = false
    private var isSleeping = false
    private var lastEventSeq = 0
    private var lastHandledPingSeq = 0
    private var pingAlertOpen = false

    private var clipTimer: Timer?
    private var fallbackTimer: Timer?
    private var heartbeatTimer: Timer?

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "❖ OS"
        statusItem.button?.toolTip = "ShikharOS Continuity (Battery Optimized)"

        if let cur = NSPasteboard.general.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines), !cur.isEmpty {
            lastClipHash = sha256Hex(cur)
        }

        let wsNc = NSWorkspace.shared.notificationCenter
        wsNc.addObserver(self, selector: #selector(onSystemSleep), name: NSWorkspace.willSleepNotification, object: nil)
        wsNc.addObserver(self, selector: #selector(onSystemSleep), name: NSWorkspace.screensDidSleepNotification, object: nil)
        wsNc.addObserver(self, selector: #selector(onSystemWake), name: NSWorkspace.didWakeNotification, object: nil)
        wsNc.addObserver(self, selector: #selector(onSystemWake), name: NSWorkspace.screensDidWakeNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(onPowerStateChanged), name: .NSProcessInfoPowerStateDidChange, object: nil)

        rebuildMenu()
        sendHeartbeat()
        refreshState()
        connectSSE()
        scheduleAdaptiveTimers()
    }

    private func scheduleAdaptiveTimers() {
        clipTimer?.invalidate()
        fallbackTimer?.invalidate()
        heartbeatTimer?.invalidate()
        guard !isSleeping else { return }

        let lowPower = ProcessInfo.processInfo.isLowPowerModeEnabled
        let clipInterval = lowPower ? 5.0 : 2.5
        let fallbackInterval = lowPower ? 120.0 : 60.0
        let hbInterval = lowPower ? 300.0 : 120.0

        clipTimer = Timer.scheduledTimer(withTimeInterval: clipInterval, repeats: true) { [weak self] _ in
            self?.checkLocalClipboard()
        }
        clipTimer?.tolerance = lowPower ? 2.0 : 0.8

        fallbackTimer = Timer.scheduledTimer(withTimeInterval: fallbackInterval, repeats: true) { [weak self] _ in
            // Battery optimization: only poll when SSE live stream is disconnected
            if self?.sseConnected == false { self?.refreshState() }
        }
        fallbackTimer?.tolerance = 15.0

        heartbeatTimer = Timer.scheduledTimer(withTimeInterval: hbInterval, repeats: true) { [weak self] _ in
            self?.sendHeartbeat()
        }
        heartbeatTimer?.tolerance = 20.0
    }

    @objc private func onSystemSleep() {
        isSleeping = true
        clipTimer?.invalidate()
        fallbackTimer?.invalidate()
        heartbeatTimer?.invalidate()
        sseTask?.cancel()
        sseConnected = false
    }

    @objc private func onSystemWake() {
        guard isSleeping else { return }
        isSleeping = false
        sendHeartbeat()
        refreshState()
        connectSSE()
        scheduleAdaptiveTimers()
    }

    @objc private func onPowerStateChanged() {
        DispatchQueue.main.async { [weak self] in
            self?.scheduleAdaptiveTimers()
            self?.rebuildMenu()
        }
    }

    private func connectSSE() {
        sseTask?.cancel()
        sseSession?.invalidateAndCancel()
        sseBuffer = ""
        sseConnected = false
        guard !isSleeping, !cfg.token.isEmpty,
              let url = URL(string: "\(cfg.url)/v1/device/continuity/stream?since=\(lastEventSeq)") else {
            rebuildMenu()
            return
        }
        let conf = URLSessionConfiguration.default
        conf.timeoutIntervalForRequest = 75
        conf.timeoutIntervalForResource = 0
        sseSession = URLSession(configuration: conf, delegate: self, delegateQueue: .main)
        var req = URLRequest(url: url)
        req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        sseTask = sseSession?.dataTask(with: req)
        sseTask?.resume()
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse, completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        if let http = response as? HTTPURLResponse, http.statusCode == 200 {
            sseConnected = true
            rebuildMenu()
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let chunk = String(data: data, encoding: .utf8) else { return }
        sseBuffer += chunk
        while let sepRange = sseBuffer.range(of: "\n\n") {
            let rawFrame = String(sseBuffer[..<sepRange.lowerBound])
            sseBuffer.removeSubrange(..<sepRange.upperBound)
            handleSSEFrame(rawFrame)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        sseConnected = false
        rebuildMenu()
        guard !isSleeping, !cfg.token.isEmpty else { return }
        let retryDelay = ProcessInfo.processInfo.isLowPowerModeEnabled ? 12.0 : 5.0
        DispatchQueue.main.asyncAfter(deadline: .now() + retryDelay) { [weak self] in
            self?.connectSSE()
        }
    }

    private func handleSSEFrame(_ frame: String) {
        var eventType = ""
        var dataLines: [String] = []
        for line in frame.split(separator: "\n", omittingEmptySubsequences: false) {
            if line.hasPrefix("event:") {
                eventType = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
            } else if line.hasPrefix("data:") {
                dataLines.append(line.dropFirst(5).trimmingCharacters(in: .whitespaces))
            }
        }
        guard !dataLines.isEmpty,
              let jsonData = dataLines.joined(separator: "\n").data(using: .utf8),
              let evt = try? JSONSerialization.jsonObject(with: jsonData) as? [String: Any] else { return }

        let seq = evt["id"] as? Int ?? 0
        if seq > lastEventSeq { lastEventSeq = seq }
        let etype = (evt["type"] as? String) ?? eventType
        let payload = evt["payload"] as? [String: Any] ?? [:]

        switch etype {
        case "clipboard.updated":
            applyIncomingClipboard(payload)
            refreshState()
        case "handoff.created":
            handleIncomingHandoff(payload)
            refreshState()
        case "drop.created":
            if (payload["source_device_id"] as? String) != cfg.device_id {
                let fn = payload["filename"] as? String ?? "File"
                let src = payload["source_device_name"] as? String ?? "Device"
                postMacNotification(title: "📦 AirDrop from \(src)", body: fn)
            }
            refreshState()
        case "notification.mirrored":
            let appLabel = payload["app_label"] as? String ?? "Phone"
            let title = payload["title"] as? String ?? "Notification"
            let body = payload["body"] as? String ?? ""
            postMacNotification(title: "📱 \(appLabel) · \(title)", body: body)
            refreshState()
        case "device.ping":
            if seq > lastHandledPingSeq || seq == 0 {
                lastHandledPingSeq = max(lastHandledPingSeq, seq)
                handleIncomingPing(payload)
            }
        case "connected":
            sseConnected = true
            rebuildMenu()
        default:
            refreshState()
        }
    }

    private func applyIncomingClipboard(_ item: [String: Any]) {
        guard let content = item["content"] as? String, !content.isEmpty else { return }
        lastClipboardText = content
        let srcId = item["source_device_id"] as? String ?? ""
        let h = sha256Hex(content)
        if autoSyncClipboard && srcId != cfg.device_id && h != lastClipHash {
            lastClipHash = h
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(content, forType: .string)
            lastChangeCount = NSPasteboard.general.changeCount
        }
    }

    private func handleIncomingHandoff(_ item: [String: Any]) {
        let target = (item["target_device_id"] as? String ?? "").trimmingCharacters(in: .whitespaces)
        if !target.isEmpty && target != cfg.device_id { return }
        if (item["source_device_id"] as? String) == cfg.device_id { return }
        let src = item["source_device_name"] as? String ?? "Device"
        let title = item["title"] as? String ?? "Handoff"
        postMacNotification(title: "↗ Handoff from \(src)", body: title)
    }

    private func handleIncomingPing(_ payload: [String: Any]) {
        let target = (payload["target_device_id"] as? String ?? "").trimmingCharacters(in: .whitespaces)
        if !target.isEmpty && target != cfg.device_id { return }
        let src = payload["source_device_name"] as? String ?? "ShikharOS"
        let msg = payload["message"] as? String ?? "Find My MacBook ping"

        postMacNotification(title: "🔔 Ping from \(src)", body: msg, sound: "Ping")
        NSSound(named: NSSound.Name("Ping"))?.play()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
            NSSound(named: NSSound.Name("Ping"))?.play()
        }

        statusItem.button?.title = "❖ 🔔 PING!"
        DispatchQueue.main.asyncAfter(deadline: .now() + 6.0) { [weak self] in
            self?.statusItem.button?.title = "❖ OS"
        }

        if !pingAlertOpen {
            pingAlertOpen = true
            NSApp.activate(ignoringOtherApps: true)
            let alert = NSAlert()
            alert.messageText = "🔔 Ping from \(src)"
            alert.informativeText = msg
            alert.addButton(withTitle: "Got it")
            alert.runModal()
            pingAlertOpen = false
        }
    }

    private func request(_ path: String, method: String = "GET", body: [String: Any]? = nil, completion: ((Any?) -> Void)? = nil) {
        guard !cfg.token.isEmpty, let url = URL(string: "\(cfg.url)\(path)") else {
            completion?(nil)
            return
        }
        var req = URLRequest(url: url, timeoutInterval: 20)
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
        let (batt, charging) = readMacBattery()
        var body: [String: Any] = [
            "device_id": cfg.device_id,
            "name": cfg.device_name,
            "platform": "mac",
            "active_app": NSWorkspace.shared.frontmostApplication?.localizedName ?? "",
            "capabilities": "clipboard,handoff,drops,notifications,menubar,sse"
        ]
        if let b = batt { body["battery_level"] = b }
        if let c = charging { body["is_charging"] = c }
        request("/v1/device/continuity/heartbeat", method: "POST", body: body)
    }

    private func refreshState() {
        request("/v1/device/continuity/state?device_id=\(cfg.device_id)") { [weak self] json in
            guard let self = self, let dict = json as? [String: Any] else { return }
            self.devices = dict["devices"] as? [[String: Any]] ?? []
            self.handoffs = dict["handoffs"] as? [[String: Any]] ?? []
            self.drops = dict["drops"] as? [[String: Any]] ?? []
            self.notifications = dict["mirrored_notifications"] as? [[String: Any]] ?? []
            self.counts = dict["counts"] as? [String: Any] ?? [:]
            if let seq = dict["seq"] as? Int, self.lastEventSeq == 0 {
                self.lastEventSeq = seq
            }
            if let clip = dict["latest_clipboard"] as? [String: Any] {
                self.applyIncomingClipboard(clip)
            }
            self.rebuildMenu()
        }
    }

    private func checkLocalClipboard() {
        guard autoSyncClipboard, !cfg.token.isEmpty else { return }
        // Battery optimization: O(1) integer changeCount check before reading pasteboard or hashing
        let count = NSPasteboard.general.changeCount
        guard count != lastChangeCount else { return }
        lastChangeCount = count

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
        lastChangeCount = NSPasteboard.general.changeCount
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

    @objc private func handoffBrowserTab() {
        guard let (title, url) = activeBrowserTab() else {
            postMacNotification(title: "ShikharOS Handoff", body: "No active Safari, Chrome, or Arc tab found.")
            return
        }
        request("/v1/device/continuity/handoffs", method: "POST", body: [
            "title": String(title.prefix(160)),
            "url": url,
            "source_device_id": cfg.device_id,
            "source_device_name": cfg.device_name
        ]) { [weak self] _ in
            postMacNotification(title: "↗ Tab Sent via Handoff", body: title)
            self?.refreshState()
        }
    }

    @objc private func pickAndDropFile() {
        NSApp.activate(ignoringOtherApps: true)
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.message = "Choose a file or photo (max 5 MB) to AirDrop to Android & Web"
        guard panel.runModal() == .OK, let fileUrl = panel.url,
              let data = try? Data(contentsOf: fileUrl) else { return }
        guard data.count <= 5 * 1024 * 1024 else {
            postMacNotification(title: "AirDrop Too Large", body: "File exceeds 5 MB limit.")
            return
        }
        request("/v1/device/continuity/drops", method: "POST", body: [
            "filename": fileUrl.lastPathComponent,
            "mime_type": "application/octet-stream",
            "data_b64": data.base64EncodedString(),
            "source_device_id": cfg.device_id,
            "source_device_name": cfg.device_name
        ]) { [weak self] _ in
            postMacNotification(title: "📦 Dropped", body: fileUrl.lastPathComponent)
            self?.refreshState()
        }
    }

    @objc private func downloadDropItem(_ sender: NSMenuItem) {
        guard let item = sender.representedObject as? [String: Any],
              let id = item["id"] as? Int,
              let filename = item["filename"] as? String,
              let url = URL(string: "\(cfg.url)/v1/device/continuity/drops/\(id)/download") else { return }
        var req = URLRequest(url: url, timeoutInterval: 30)
        req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
        URLSession.shared.dataTask(with: req) { data, resp, _ in
            guard let data = data, (resp as? HTTPURLResponse)?.statusCode == 200 else { return }
            let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads/ShikharOS Drops")
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let dest = dir.appendingPathComponent(filename)
            try? data.write(to: dest)
            DispatchQueue.main.async {
                NSWorkspace.shared.activateFileViewerSelecting([dest])
            }
        }.resume()
    }

    @objc private func dismissAllNotifications() {
        request("/v1/device/continuity/notifications/dismiss?notif_id=0", method: "PATCH") { [weak self] _ in
            self?.refreshState()
        }
    }

    @objc private func openHandoffItem(_ sender: NSMenuItem) {
        guard let item = sender.representedObject as? [String: Any],
              let id = item["id"] as? Int else { return }
        if let urlStr = item["url"] as? String, !urlStr.isEmpty, let u = URL(string: urlStr) {
            NSWorkspace.shared.open(u)
        } else if let text = item["text"] as? String, !text.isEmpty {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            lastChangeCount = NSPasteboard.general.changeCount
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
        if !sseConnected { connectSSE() }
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
            connectSSE()
        }
    }

    @objc private func quitApp() { NSApp.terminate(nil) }

    private func rebuildMenu() {
        let menu = NSMenu()
        let lpTag = ProcessInfo.processInfo.isLowPowerModeEnabled ? " [Eco]" : ""
        let tCnt = counts["open_tasks"] as? Int ?? 0
        let wCnt = counts["unread_whatsapp"] as? Int ?? 0
        let liveText = cfg.token.isEmpty
            ? "ShikharOS · Configure token first"
            : (sseConnected ? "● Live Sync\(lpTag) · \(devices.count) dev · \(tCnt) tasks · \(wCnt) WA" : "○ Reconnecting\(lpTag)... · \(devices.count) dev")
        let header = NSMenuItem(title: liveText, action: nil, keyEquivalent: "")
        header.isEnabled = false
        menu.addItem(header)
        menu.addItem(.separator())

        let clipPreview = lastClipboardText.isEmpty ? "(empty)" : String(lastClipboardText.replacingOccurrences(of: "\n", with: " ").prefix(40))
        let copyItem = NSMenuItem(title: "Clipboard: \(clipPreview)", action: #selector(copyLatestRemote), keyEquivalent: "c")
        copyItem.target = self
        menu.addItem(copyItem)

        let autoItem = NSMenuItem(title: "Auto-Sync Mac Clipboard", action: #selector(toggleClipboardSync), keyEquivalent: "")
        autoItem.target = self
        autoItem.state = autoSyncClipboard ? .on : .off
        menu.addItem(autoItem)

        let sendTab = NSMenuItem(title: "Send Active Browser Tab ↗", action: #selector(handoffBrowserTab), keyEquivalent: "t")
        sendTab.target = self
        menu.addItem(sendTab)

        let sendHo = NSMenuItem(title: "Send Clipboard via Handoff ↗", action: #selector(handoffClipboard), keyEquivalent: "h")
        sendHo.target = self
        menu.addItem(sendHo)

        let dropPick = NSMenuItem(title: "AirDrop File / Photo...", action: #selector(pickAndDropFile), keyEquivalent: "d")
        dropPick.target = self
        menu.addItem(dropPick)

        menu.addItem(.separator())
        let hoHeader = NSMenuItem(title: "Pending Handoffs (\(handoffs.count)) & Drops (\(drops.count))", action: nil, keyEquivalent: "")
        hoHeader.isEnabled = false
        menu.addItem(hoHeader)
        for h in handoffs.prefix(4) {
            let title = (h["title"] as? String ?? "Handoff").prefix(40)
            let src = h["source_device_name"] as? String ?? "Device"
            let it = NSMenuItem(title: "  ↗ \(title) (\(src))", action: #selector(openHandoffItem(_:)), keyEquivalent: "")
            it.representedObject = h
            it.target = self
            menu.addItem(it)
        }
        for d in drops.prefix(4) {
            let fn = (d["filename"] as? String ?? "File").prefix(36)
            let kb = max(1, ((d["size_bytes"] as? Int) ?? 0) / 1024)
            let it = NSMenuItem(title: "  📦 \(fn) (\(kb) KB)", action: #selector(downloadDropItem(_:)), keyEquivalent: "")
            it.representedObject = d
            it.target = self
            menu.addItem(it)
        }

        if !notifications.isEmpty {
            menu.addItem(.separator())
            let nHeader = NSMenuItem(title: "Phone Notifications (\(notifications.count)) — Clear", action: #selector(dismissAllNotifications), keyEquivalent: "")
            nHeader.target = self
            menu.addItem(nHeader)
            for n in notifications.prefix(4) {
                let appL = n["app_label"] as? String ?? "Phone"
                let title = (n["title"] as? String ?? "").prefix(32)
                let it = NSMenuItem(title: "  📱 [\(appL)] \(title)", action: #selector(openWebDashboard), keyEquivalent: "")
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
