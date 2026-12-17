import AppKit
import Foundation

/// ShikharOS Drop Shelf & Screenshot Watcher
/// - Uses kernel kqueue (0% polling) on your Desktop/Screenshot folder to auto-AirDrop new macOS screenshots to Android & Web.
/// - Includes a compact floating Drag-and-Drop Shelf window for instant file drops (<= 5 MB).
final class DropDropView: NSView {
    var onDropFiles: (([URL]) -> Void)?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        registerForDraggedTypes([.fileURL])
        wantsLayer = true
        layer?.backgroundColor = NSColor(calibratedRed: 0.14, green: 0.16, blue: 0.17, alpha: 0.94).cgColor
        layer?.cornerRadius = 14
        layer?.borderWidth = 1.5
        layer?.borderColor = NSColor(calibratedRed: 1.0, green: 0.35, blue: 0.0, alpha: 0.75).cgColor
    }

    required init?(coder: NSCoder) { fatalError() }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        layer?.borderColor = NSColor.white.cgColor
        return .copy
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        layer?.borderColor = NSColor(calibratedRed: 1.0, green: 0.35, blue: 0.0, alpha: 0.75).cgColor
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        layer?.borderColor = NSColor(calibratedRed: 1.0, green: 0.35, blue: 0.0, alpha: 0.75).cgColor
        guard let urls = sender.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL],
              !urls.isEmpty else { return false }
        onDropFiles?(urls)
        return true
    }
}

final class ShelfApp: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var shelfWindow: NSPanel!
    private var statusText: NSTextField!
    private var autoDropScreenshots = true
    private var watchSource: DispatchSourceFileSystemObject?
    private var watchFd: Int32 = -1
    private var knownFiles: Set<String> = []
    private var watchFolder: URL!

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "📦 Shelf"
        statusItem.button?.toolTip = "ShikharOS AirDrop Shelf & Screenshot Sync"

        watchFolder = resolveScreenshotFolder()
        buildShelfWindow()
        startKernelWatcher()
        rebuildMenu()
    }

    private func resolveScreenshotFolder() -> URL {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/defaults")
        proc.arguments = ["read", "com.apple.screencapture", "location"]
        let pipe = Pipe()
        proc.standardOutput = pipe
        if (try? proc.run()) != nil {
            proc.waitUntilExit()
            let raw = (String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !raw.isEmpty {
                let expanded = NSString(string: raw).expandingTildeInPath
                if FileManager.default.fileExists(atPath: expanded) {
                    return URL(fileURLWithPath: expanded)
                }
            }
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Desktop")
    }

    private func buildShelfWindow() {
        let w: CGFloat = 230
        let h: CGFloat = 86
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1280, height: 800)
        let rect = NSRect(x: screen.maxX - w - 20, y: screen.maxY - h - 20, width: w, height: h)

        shelfWindow = NSPanel(
            contentRect: rect,
            styleMask: [.titled, .nonactivatingPanel, .closable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        shelfWindow.level = .floating
        shelfWindow.titleVisibility = .hidden
        shelfWindow.titlebarAppearsTransparent = true
        shelfWindow.isMovableByWindowBackground = true

        let dropView = DropDropView(frame: NSRect(x: 0, y: 0, width: w, height: h))
        dropView.onDropFiles = { [weak self] urls in
            for u in urls.prefix(3) { self?.uploadFile(u) }
        }
        let title = NSTextField(labelWithString: "📦 ShikharOS Drop Shelf")
        title.frame = NSRect(x: 14, y: h - 30, width: w - 28, height: 18)
        title.font = NSFont.systemFont(ofSize: 12, weight: .bold)
        title.textColor = .white
        dropView.addSubview(title)

        statusText = NSTextField(wrappingLabelWithString: "Drag file/photo here (≤5 MB)\nto AirDrop to Android & Web")
        statusText.frame = NSRect(x: 14, y: 12, width: w - 28, height: 38)
        statusText.font = NSFont.systemFont(ofSize: 10.5)
        statusText.textColor = NSColor(white: 0.85, alpha: 1.0)
        dropView.addSubview(statusText)

        shelfWindow.contentView = dropView
    }

    private func startKernelWatcher() {
        let items = (try? FileManager.default.contentsOfDirectory(atPath: watchFolder.path)) ?? []
        knownFiles = Set(items)

        watchFd = open(watchFolder.path, O_EVTONLY)
        guard watchFd >= 0 else { return }
        let src = DispatchSource.makeFileSystemObjectSource(fileDescriptor: watchFd, eventMask: .write, queue: .main)
        src.setEventHandler { [weak self] in
            self?.checkNewScreenshots()
        }
        src.setCancelHandler { [weak self] in
            if let fd = self?.watchFd, fd >= 0 { close(fd) }
        }
        src.resume()
        watchSource = src
    }

    private func checkNewScreenshots() {
        guard autoDropScreenshots else { return }
        let current = (try? FileManager.default.contentsOfDirectory(atPath: watchFolder.path)) ?? []
        let added = Set(current).subtracting(knownFiles)
        knownFiles = Set(current)

        for name in added where name.lowercased().hasPrefix("screenshot") && (name.lowercased().hasSuffix(".png") || name.lowercased().hasSuffix(".jpg")) {
            let fileUrl = watchFolder.appendingPathComponent(name)
            // Small delay so macOS finishes flushing screenshot file bytes
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { [weak self] in
                self?.uploadFile(fileUrl, prefix: "📸 Auto-AirDropped Screenshot")
            }
        }
    }

    private func uploadFile(_ url: URL, prefix: String = "📦 AirDropped") {
        guard let data = try? Data(contentsOf: url), !data.isEmpty else { return }
        guard data.count <= 5 * 1024 * 1024 else {
            statusText.stringValue = "Skipped > 5 MB: \(url.lastPathComponent)"
            return
        }
        let cfg = ShikharOSClient.loadConfig()
        statusText.stringValue = "Dropping \(url.lastPathComponent)..."
        ShikharOSClient.request("/v1/device/continuity/drops", method: "POST", body: [
            "filename": url.lastPathComponent,
            "mime_type": url.pathExtension.lowercased() == "png" ? "image/png" : "application/octet-stream",
            "data_b64": data.base64EncodedString(),
            "source_device_id": cfg.device_id,
            "source_device_name": cfg.device_name
        ]) { code, _ in
            if ShikharOSClient.isOK(code) {
                self.statusText.stringValue = "✓ Sent \(url.lastPathComponent)"
                ShikharOSClient.notify(title: prefix, body: url.lastPathComponent)
            } else {
                self.statusText.stringValue = "Drop failed (HTTP \(code))"
            }
        }
    }

    @objc private func toggleShelfWindow() {
        if shelfWindow.isVisible {
            shelfWindow.orderOut(nil)
        } else {
            shelfWindow.makeKeyAndOrderFront(nil)
        }
    }

    @objc private func toggleAutoScreenshots() {
        autoDropScreenshots.toggle()
        rebuildMenu()
    }

    @objc private func quitApp() { NSApp.terminate(nil) }

    private func rebuildMenu() {
        let menu = NSMenu()
        let toggleWin = NSMenuItem(title: "Show / Hide Floating Drop Shelf", action: #selector(toggleShelfWindow), keyEquivalent: "s")
        toggleWin.target = self
        menu.addItem(toggleWin)

        let autoSc = NSMenuItem(title: "Auto-AirDrop New Screenshots", action: #selector(toggleAutoScreenshots), keyEquivalent: "")
        autoSc.target = self
        autoSc.state = autoDropScreenshots ? .on : .off
        menu.addItem(autoSc)

        menu.addItem(.separator())
        let folderInfo = NSMenuItem(title: "Watching: \(watchFolder.lastPathComponent) (kqueue)", action: nil, keyEquivalent: "")
        folderInfo.isEnabled = false
        menu.addItem(folderInfo)

        let quit = NSMenuItem(title: "Quit Drop Shelf", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        statusItem.menu = menu
    }
}

@main
enum ShelfEntry {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let delegate = ShelfApp()
        app.delegate = delegate
        app.run()
    }
}
