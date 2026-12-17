import AppKit
import Carbon
import Foundation

/// ShikharOS Quick Command Palette (Option+Space global hotkey)
/// Capture tasks, exact-alarm reminders, expenses, notes, bookmarks, Handoffs, or search everything in <1s.
final class SpotlightHUDApp: NSObject, NSApplicationDelegate, NSTextFieldDelegate {
    private var statusItem: NSStatusItem!
    private var panel: NSPanel!
    private var inputField: NSTextField!
    private var statusLabel: NSTextField!
    private var hotKeyRef: EventHotKeyRef?

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "⌘OS"
        statusItem.button?.toolTip = "ShikharOS Quick Command (⌥Space)"
        let menu = NSMenu()
        menu.addItem(withTitle: "Toggle Quick Command (⌥Space)", action: #selector(togglePanel), keyEquivalent: " ")
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Quick Command", action: #selector(quitApp), keyEquivalent: "q")
        for it in menu.items { it.target = self }
        statusItem.menu = menu

        buildPanel()
        registerGlobalHotKey()
    }

    private func buildPanel() {
        let w: CGFloat = 640
        let h: CGFloat = 152
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1280, height: 800)
        let rect = NSRect(x: screen.midX - w / 2, y: screen.midY + 80, width: w, height: h)

        panel = NSPanel(
            contentRect: rect,
            styleMask: [.titled, .nonactivatingPanel, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        panel.level = .floating
        panel.isFloatingPanel = true
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isMovableByWindowBackground = true
        panel.backgroundColor = NSColor(calibratedRed: 0.14, green: 0.16, blue: 0.17, alpha: 0.97)
        panel.hasShadow = true

        let root = NSView(frame: NSRect(x: 0, y: 0, width: w, height: h))
        root.wantsLayer = true
        root.layer?.cornerRadius = 14

        let header = NSTextField(labelWithString: "ShikharOS Quick Command  ·  t task | r reminder | e expense | n note | h handoff | ? search")
        header.frame = NSRect(x: 18, y: h - 30, width: w - 36, height: 18)
        header.font = NSFont.monospacedSystemFont(ofSize: 10.5, weight: .medium)
        header.textColor = NSColor(calibratedRed: 0.79, green: 0.86, blue: 0.99, alpha: 1.0)
        root.addView(header)

        inputField = NSTextField(frame: NSRect(x: 18, y: h - 76, width: w - 36, height: 34))
        inputField.font = NSFont.systemFont(ofSize: 17, weight: .regular)
        inputField.textColor = .white
        inputField.backgroundColor = NSColor(white: 1.0, alpha: 0.08)
        inputField.isBordered = false
        inputField.focusRingType = .none
        inputField.placeholderString = "e.g. t Review PR @Work !P1   |   r Call mom in 30m   |   e 420 Blue Tokai"
        inputField.delegate = self
        root.addView(inputField)

        statusLabel = NSTextField(wrappingLabelWithString: "Press Enter to run · Esc to close · Option+Space anytime")
        statusLabel.frame = NSRect(x: 18, y: 12, width: w - 36, height: 52)
        statusLabel.font = NSFont.monospacedSystemFont(ofSize: 11.0, weight: .regular)
        statusLabel.textColor = NSColor(white: 0.82, alpha: 1.0)
        root.addView(statusLabel)

        panel.contentView = root
    }

    private func registerGlobalHotKey() {
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(GetApplicationEventTarget(), { _, _, userData in
            guard let ptr = userData else { return noErr }
            let me = Unmanaged<SpotlightHUDApp>.fromOpaque(ptr).takeUnretainedValue()
            DispatchQueue.main.async { me.togglePanel() }
            return noErr
        }, 1, &spec, selfPtr, nil)

        let hkId = EventHotKeyID(signature: OSType(0x534F5348), id: 1) // "SOSH"
        RegisterEventHotKey(UInt32(kVK_Space), UInt32(optionKey), hkId, GetApplicationEventTarget(), 0, &hotKeyRef)
    }

    @objc func togglePanel() {
        if panel.isVisible {
            panel.orderOut(nil)
        } else {
            NSApp.activate(ignoringOtherApps: true)
            panel.center()
            panel.makeKeyAndOrderFront(nil)
            panel.makeFirstResponder(inputField)
        }
    }

    @objc private func quitApp() { NSApp.terminate(nil) }

    func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
        if commandSelector == #selector(NSResponder.cancelOperation(_:)) {
            panel.orderOut(nil)
            return true
        }
        if commandSelector == #selector(NSResponder.insertNewline(_:)) {
            executeCommand(inputField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines))
            return true
        }
        return false
    }

    private func executeCommand(_ raw: String) {
        guard !raw.isEmpty else { return }
        let parts = raw.split(separator: " ", maxSplits: 1).map(String.init)
        let cmd = parts[0].lowercased()
        let arg = parts.count > 1 ? parts[1].trimmingCharacters(in: .whitespaces) : ""

        switch cmd {
        case "t", "task":
            handleTask(arg)
        case "r", "rem", "remind":
            handleReminder(arg)
        case "e", "exp", "spend":
            handleTransaction(arg, direction: "debit")
        case "+", "inc", "income":
            handleTransaction(arg, direction: "credit")
        case "n", "note":
            handleNote(arg)
        case "b", "bm", "bookmark":
            handleBookmark(arg)
        case "h", "handoff":
            handleHandoff(arg)
        case "?", "s", "search":
            handleSearch(arg)
        default:
            handleSearch(raw)
        }
    }

    private func handleTask(_ arg: String) {
        var title = arg
        var project = "Inbox"
        var prio = "P2"
        for tok in arg.split(separator: " ").map(String.init) {
            if tok.hasPrefix("@") && tok.count > 1 {
                project = String(tok.dropFirst())
                title = title.replacingOccurrences(of: tok, with: "")
            } else if tok.hasPrefix("!") && ["!P0", "!P1", "!P2", "!P3"].contains(tok.uppercased()) {
                prio = String(tok.dropFirst()).uppercased()
                title = title.replacingOccurrences(of: tok, with: "")
            }
        }
        title = title.replacingOccurrences(of: "  ", with: " ").trimmingCharacters(in: .whitespaces)
        guard !title.isEmpty else { statusLabel.stringValue = "Enter task title: t Fix bug @Work !P1"; return }
        statusLabel.stringValue = "Creating task..."
        ShikharOSClient.request("/v1/device/tasks", method: "POST", body: ["title": title, "project": project, "priority": prio]) { code, _ in
            let ok = ShikharOSClient.isOK(code)
            self.finish(ok ? "✓ Task [\(prio)] added to \(project): \(title)" : "HTTP \(code)", clear: ok)
        }
    }

    private func handleReminder(_ arg: String) {
        // Supports: `r Call mom in 30m` or `r Pay rent in 2h` or `r Standup 18:30`
        let now = Date()
        var due = now.addingTimeInterval(3600)
        var title = arg
        if let mRange = arg.range(of: #"\bin\s+(\d+)\s*([mh])\b"#, options: [.regularExpression, .caseInsensitive]) {
            let sub = String(arg[mRange]).lowercased()
            let digits = Int(sub.components(separatedBy: CharacterSet.decimalDigits.inverted).joined()) ?? 30
            due = now.addingTimeInterval(TimeInterval(digits * (sub.hasSuffix("h") ? 3600 : 60)))
            title.removeSubrange(mRange)
        } else if let tRange = arg.range(of: #"\b(\d{1,2}):(\d{2})\b"#, options: .regularExpression) {
            let hm = String(arg[tRange]).split(separator: ":").compactMap { Int($0) }
            if hm.count == 2 {
                var cal = Calendar.current
                cal.timeZone = .current
                if var candidate = cal.date(bySettingHour: hm[0], minute: hm[1], second: 0, of: now) {
                    if candidate <= now { candidate = cal.date(byAdding: .day, value: 1, to: candidate) ?? candidate }
                    due = candidate
                }
            }
            title.removeSubrange(tRange)
        }
        title = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { statusLabel.stringValue = "Enter reminder: r Drink water in 30m"; return }
        let iso = ISO8601DateFormatter().string(from: due)
        statusLabel.stringValue = "Scheduling reminder..."
        ShikharOSClient.request("/v1/device/reminders", method: "POST", body: ["title": title, "due_at": iso]) { code, _ in
            let ok = ShikharOSClient.isOK(code)
            self.finish(ok ? "⏰ Reminder scheduled (Android + FCM synced): \(title)" : "HTTP \(code)", clear: ok)
        }
    }

    private func handleTransaction(_ arg: String, direction: String) {
        let bits = arg.split(separator: " ", maxSplits: 1).map(String.init)
        guard let amt = Double(bits.first ?? ""), amt > 0 else {
            statusLabel.stringValue = "Format: e 420 Blue Tokai"; return
        }
        let merchant = bits.count > 1 ? bits[1] : "Quick Entry"
        ShikharOSClient.request("/v1/device/transactions", method: "POST", body: ["amount": amt, "merchant": merchant, "direction": direction]) { code, _ in
            let ok = ShikharOSClient.isOK(code)
            self.finish(ok ? "₹\(amt) (\(direction)) logged at \(merchant)" : "HTTP \(code)", clear: ok)
        }
    }

    private func handleNote(_ arg: String) {
        let bits = arg.split(separator: "|", maxSplits: 1).map { String($0).trimmingCharacters(in: .whitespaces) }
        guard let first = bits.first, !first.isEmpty else { statusLabel.stringValue = "Format: n Title | Content"; return }
        let title = bits.count > 1 ? first : "Quick Note"
        let content = bits.count > 1 ? bits[1] : first
        ShikharOSClient.request("/v1/device/notes", method: "POST", body: ["title": title, "content": content, "tags": "mac-quick"]) { code, _ in
            let ok = ShikharOSClient.isOK(code)
            self.finish(ok ? "📝 Note saved: \(title)" : "HTTP \(code)", clear: ok)
        }
    }

    private func handleBookmark(_ arg: String) {
        let tab = ShikharOSClient.activeBrowserTab()
        let bits = arg.split(separator: " ", maxSplits: 1).map(String.init)
        let url = (bits.first?.hasPrefix("http") == true) ? bits[0] : (tab?.1 ?? "")
        let title = (bits.first?.hasPrefix("http") == true) ? (bits.count > 1 ? bits[1] : (tab?.0 ?? url)) : (arg.isEmpty ? (tab?.0 ?? url) : arg)
        guard url.hasPrefix("http") else { statusLabel.stringValue = "Open a browser tab or pass: b https://... Title"; return }
        ShikharOSClient.request("/v1/device/bookmarks", method: "POST", body: ["title": title, "url": url, "tags": "mac"]) { code, _ in
            let ok = ShikharOSClient.isOK(code)
            self.finish(ok ? "🔖 Bookmarked: \(title)" : "HTTP \(code)", clear: ok)
        }
    }

    private func handleHandoff(_ arg: String) {
        let cfg = ShikharOSClient.loadConfig()
        let tab = ShikharOSClient.activeBrowserTab()
        let url = arg.hasPrefix("http") ? arg : (tab?.1 ?? "")
        let title = !arg.isEmpty ? arg : (tab?.0 ?? "Handoff from Mac")
        ShikharOSClient.request("/v1/device/continuity/handoffs", method: "POST", body: [
            "title": String(title.prefix(160)),
            "url": url,
            "text": url.isEmpty ? arg : "",
            "source_device_id": cfg.device_id,
            "source_device_name": cfg.device_name
        ]) { code, _ in
            let ok = ShikharOSClient.isOK(code)
            self.finish(ok ? "↗ Sent Handoff to Android & Web: \(title)" : "HTTP \(code)", clear: ok)
        }
    }

    private func handleSearch(_ query: String) {
        let enc = query.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? query
        statusLabel.stringValue = "Searching ShikharOS..."
        ShikharOSClient.request("/v1/device/search?q=\(enc)&limit=5") { code, json in
            guard code == 200, let dict = json as? [String: Any], let res = dict["results"] as? [String: [[String: Any]]] else {
                self.statusLabel.stringValue = "Search error HTTP \(code)"
                return
            }
            let hits = dict["total_hits"] as? Int ?? 0
            let lines = res.keys.sorted().prefix(3).compactMap { k -> String? in
                guard let arr = res[k], let first = arr.first else { return nil }
                let label = (first["title"] ?? first["merchant"] ?? first["chat_name"] ?? first["content"] ?? "") as? String ?? ""
                return "[\(k): \(arr.count)] \(label.prefix(55))"
            }
            self.statusLabel.stringValue = hits == 0 ? "No matches for '\(query)'" : "\(hits) hit(s): " + lines.joined(separator: "  ·  ")
        }
    }

    private func finish(_ msg: String, clear: Bool) {
        statusLabel.stringValue = msg
        if clear {
            inputField.stringValue = ""
            ShikharOSClient.notify(title: "ShikharOS Quick Command", body: msg)
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { self.panel.orderOut(nil) }
        }
    }
}

extension NSView {
    func addView(_ view: NSView) { addSubview(view) }
}

@main
enum SpotlightEntry {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let delegate = SpotlightHUDApp()
        app.delegate = delegate
        app.run()
    }
}
