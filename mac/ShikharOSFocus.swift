import AppKit
import Foundation

/// ShikharOS Deep Work Focus Timer (Menu Bar)
/// Battery-friendly: zero timers run while idle. Auto-logs "Deep Work" habit + syncs open tasks.
final class FocusMenuApp: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var countdownTimer: Timer?
    private var remainingSeconds = 0
    private var totalSprintMinutes = 25
    private var isBreak = false
    private var openTasks: [[String: Any]] = []
    private var activeTask: [String: Any]?

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        updateTitle()
        refreshTasks()
        rebuildMenu()
    }

    private func updateTitle() {
        if remainingSeconds > 0 {
            let mins = remainingSeconds / 60
            let secs = remainingSeconds % 60
            let icon = isBreak ? "☕" : "⏱"
            statusItem.button?.title = String(format: "%@ %02d:%02d", icon, mins, secs)
        } else {
            statusItem.button?.title = "⏱ Focus"
        }
    }

    private func refreshTasks() {
        ShikharOSClient.request("/v1/device/dashboard?limit=10") { code, json in
            guard code == 200, let dict = json as? [String: Any] else { return }
            self.openTasks = dict["tasks"] as? [[String: Any]] ?? []
            self.rebuildMenu()
        }
    }

    private func startSprint(minutes: Int, breakMode: Bool) {
        countdownTimer?.invalidate()
        isBreak = breakMode
        if !breakMode { totalSprintMinutes = minutes }
        remainingSeconds = minutes * 60
        updateTitle()
        rebuildMenu()

        if !breakMode, let task = activeTask, let tid = task["id"] as? Int {
            ShikharOSClient.request("/v1/device/tasks/\(tid)/status", method: "PATCH", body: ["status": "in_progress"]) { _, _ in }
        }

        countdownTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            self.remainingSeconds -= 1
            if self.remainingSeconds <= 0 {
                self.completeTimer()
            } else {
                self.updateTitle()
            }
        }
        countdownTimer?.tolerance = 0.25
    }

    private func completeTimer() {
        countdownTimer?.invalidate()
        countdownTimer = nil
        remainingSeconds = 0
        updateTitle()
        NSSound(named: NSSound.Name("Glass"))?.play()

        if isBreak {
            isBreak = false
            ShikharOSClient.notify(title: "☕ Break Complete", body: "Ready for another deep work sprint.")
            rebuildMenu()
            return
        }

        let taskTitle = (activeTask?["title"] as? String) ?? "Deep Work Sprint"
        ShikharOSClient.request("/v1/device/habits/log", method: "POST", body: [
            "name": "Deep Work",
            "count": 1,
            "target_per_day": 4,
            "unit": "sprints",
            "notes": "\(totalSprintMinutes)m: \(taskTitle)"
        ]) { code, _ in
            let msg = ShikharOSClient.isOK(code)
                ? "Logged \(self.totalSprintMinutes)m sprint to ShikharOS Deep Work habit!"
                : "Sprint finished! (Sync HTTP \(code))"
            ShikharOSClient.notify(title: "✅ Focus Sprint Complete", body: msg)
            self.rebuildMenu()
        }
    }

    @objc private func start25() { startSprint(minutes: 25, breakMode: false) }
    @objc private func start50() { startSprint(minutes: 50, breakMode: false) }
    @objc private func startBreak5() { startSprint(minutes: 5, breakMode: true) }

    @objc private func stopTimer() {
        countdownTimer?.invalidate()
        countdownTimer = nil
        remainingSeconds = 0
        isBreak = false
        updateTitle()
        rebuildMenu()
    }

    @objc private func selectTask(_ sender: NSMenuItem) {
        activeTask = sender.representedObject as? [String: Any]
        rebuildMenu()
    }

    @objc private func completeActiveTask() {
        guard let tid = activeTask?["id"] as? Int, let title = activeTask?["title"] as? String else { return }
        ShikharOSClient.request("/v1/device/tasks/\(tid)/status", method: "PATCH", body: ["status": "done"]) { code, _ in
            if ShikharOSClient.isOK(code) {
                ShikharOSClient.notify(title: "✓ Task Completed", body: title)
                self.activeTask = nil
                self.refreshTasks()
            }
        }
    }

    @objc private func reloadTasks() { refreshTasks() }
    @objc private func quitApp() { NSApp.terminate(nil) }

    private func rebuildMenu() {
        let menu = NSMenu()
        let curTaskTitle = (activeTask?["title"] as? String) ?? "No task locked (General Deep Work)"
        let head = NSMenuItem(title: "Target: \(curTaskTitle.prefix(42))", action: nil, keyEquivalent: "")
        head.isEnabled = false
        menu.addItem(head)
        menu.addItem(.separator())

        let s25 = NSMenuItem(title: "Start 25m Sprint", action: #selector(start25), keyEquivalent: "1")
        let s50 = NSMenuItem(title: "Start 50m Deep Block", action: #selector(start50), keyEquivalent: "2")
        let brk = NSMenuItem(title: "Start 5m Break", action: #selector(startBreak5), keyEquivalent: "b")
        [s25, s50, brk].forEach { $0.target = self; menu.addItem($0) }

        if remainingSeconds > 0 {
            let stp = NSMenuItem(title: "Stop Timer", action: #selector(stopTimer), keyEquivalent: "x")
            stp.target = self
            menu.addItem(stp)
        }
        if activeTask != nil {
            let done = NSMenuItem(title: "Mark Locked Task Done ✓", action: #selector(completeActiveTask), keyEquivalent: "d")
            done.target = self
            menu.addItem(done)
        }

        menu.addItem(.separator())
        let th = NSMenuItem(title: "Lock onto ShikharOS Task:", action: nil, keyEquivalent: "")
        th.isEnabled = false
        menu.addItem(th)
        for t in openTasks.prefix(7) {
            let title = t["title"] as? String ?? "Task"
            let prio = t["priority"] as? String ?? "P2"
            let item = NSMenuItem(title: "  [\(prio)] \(title.prefix(40))", action: #selector(selectTask(_:)), keyEquivalent: "")
            item.representedObject = t
            item.target = self
            if (t["id"] as? Int) == (activeTask?["id"] as? Int) { item.state = .on }
            menu.addItem(item)
        }

        menu.addItem(.separator())
        let ref = NSMenuItem(title: "Refresh Tasks", action: #selector(reloadTasks), keyEquivalent: "r")
        ref.target = self
        menu.addItem(ref)
        let quit = NSMenuItem(title: "Quit Focus Timer", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        statusItem.menu = menu
    }
}

@main
enum FocusEntry {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let delegate = FocusMenuApp()
        app.delegate = delegate
        app.run()
    }
}
