import AppKit
import Foundation
import WebKit

final class WindowChromeView: NSView {
    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        // The traffic lights sit directly over the web content.  Keep this
        // layer transparent so the borderless window has no artificial bar.
        wantsLayer = false
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func mouseDown(with event: NSEvent) {
        guard let window else { return }
        if event.clickCount == 2 {
            window.zoom(nil)
        } else {
            window.performDrag(with: event)
        }
    }
}

final class TrafficLightButton: NSButton {
    private let fillColor: NSColor

    init(color: NSColor, target: AnyObject, action: Selector) {
        self.fillColor = color
        super.init(frame: .zero)
        title = ""
        isBordered = false
        focusRingType = .none
        self.target = target
        self.action = action
        setButtonType(.momentaryPushIn)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func draw(_ dirtyRect: NSRect) {
        fillColor.setFill()
        NSBezierPath(ovalIn: bounds.insetBy(dx: 1, dy: 1)).fill()
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    private let port = 8787
    private let titlebarHeight: CGFloat = 28
    private var window: NSWindow?
    private var normalWindowFrame: NSRect?
    private var webView: WKWebView?
    private var serverProcess: Process?
    private var ownsServer = false
    private var projectRoot: URL?
    private var serverRoot: URL?
    private var dataRoot: URL?
    private var configurationURL: URL?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        projectRoot = locateProjectRoot()
        guard prepareRuntime() else {
            showError("InfoStream 运行文件不完整，无法准备本地数据目录。")
            return
        }

        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = self
        view.uiDelegate = self
        view.allowsBackForwardNavigationGestures = true
        webView = view

        let visibleFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let windowMargin: CGFloat = 16
        let windowWidth = min(1440, max(900, visibleFrame.width - windowMargin * 2))
        let windowHeight = min(920, max(640, visibleFrame.height - windowMargin * 2))
        let windowFrame = NSRect(
            x: visibleFrame.midX - windowWidth / 2,
            y: visibleFrame.midY - windowHeight / 2,
            width: windowWidth,
            height: windowHeight
        )

        let window = NSWindow(
            contentRect: windowFrame,
            styleMask: [.borderless, .resizable],
            backing: .buffered,
            defer: false
        )
        window.minSize = NSSize(width: 900, height: 640)
        window.isMovableByWindowBackground = false
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true

        let rootView = NSView(frame: NSRect(origin: .zero, size: windowFrame.size))
        rootView.wantsLayer = true
        rootView.layer?.cornerRadius = 12
        rootView.layer?.masksToBounds = true

        let chrome = makeWindowChrome()
        chrome.translatesAutoresizingMaskIntoConstraints = false
        view.translatesAutoresizingMaskIntoConstraints = false
        rootView.addSubview(view)
        rootView.addSubview(chrome)
        NSLayoutConstraint.activate([
            chrome.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            chrome.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            chrome.topAnchor.constraint(equalTo: rootView.topAnchor),
            chrome.heightAnchor.constraint(equalToConstant: titlebarHeight),
            view.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            view.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            view.bottomAnchor.constraint(equalTo: rootView.bottomAnchor),
            view.topAnchor.constraint(equalTo: rootView.topAnchor)
        ])
        window.contentView = rootView
        window.isReleasedWhenClosed = false
        self.window = window

        buildMenu()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            self?.ensureServerAndLoad()
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        guard ownsServer, let process = serverProcess, process.isRunning else { return }
        process.terminate()
        process.waitUntilExit()
    }

    // MARK: - Server lifecycle

    private func ensureServerAndLoad() {
        if waitForHealth(attempts: 3) {
            loadDashboard()
            return
        }

        guard startServer() else {
            showError("找不到 InfoStream 项目目录，无法启动本地服务。\n\n请从项目中的 desktop/build/InfoStream.app 启动，或设置 INFOSTREAM_ROOT 环境变量。")
            return
        }

        if waitForHealth(attempts: 20) {
            loadDashboard()
        } else {
            showError("本地服务没有在预期时间内启动。\n\n请检查 Python 3 是否可用，或先关闭占用 8787 端口的其他服务。")
        }
    }

    private func startServer() -> Bool {
        guard let root = serverRoot,
              let configurationURL,
              FileManager.default.fileExists(atPath: root.appendingPathComponent("app.py").path) else {
            return false
        }

        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = [
            "python3", root.appendingPathComponent("app.py").path,
            "--host", "127.0.0.1",
            "--port", String(port),
            "--config", configurationURL.path,
        ]
        process.currentDirectoryURL = root

        var environment = ProcessInfo.processInfo.environment
        let existingPath = environment["PATH"] ?? ""
        environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:" + existingPath
        process.environment = environment
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice

        do {
            try process.run()
            serverProcess = process
            ownsServer = true
            return true
        } catch {
            return false
        }
    }

    private func waitForHealth(attempts: Int) -> Bool {
        let endpoint = URL(string: "http://127.0.0.1:\(port)/api/health")!

        for _ in 0..<attempts {
            var request = URLRequest(url: endpoint)
            request.timeoutInterval = 0.6
            let semaphore = DispatchSemaphore(value: 0)
            var healthy = false
            let task = URLSession.shared.dataTask(with: request) { data, response, _ in
                if let http = response as? HTTPURLResponse,
                   http.statusCode == 200,
                   let data,
                   let body = String(data: data, encoding: .utf8),
                   body.contains("infostream-mvp") {
                    healthy = true
                }
                semaphore.signal()
            }
            task.resume()
            _ = semaphore.wait(timeout: .now() + 1.0)
            if healthy { return true }
            Thread.sleep(forTimeInterval: 0.25)
        }
        return false
    }

    private func loadDashboard() {
        DispatchQueue.main.async { [weak self] in
            guard let self, let view = self.webView,
                  let url = URL(string: "http://127.0.0.1:\(self.port)/") else { return }
            view.load(URLRequest(url: url))
        }
    }

    // MARK: - Web view behavior

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url,
              let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme),
              url.host != nil,
              url.user == nil,
              url.password == nil else {
            decisionHandler(.cancel)
            return
        }
        if scheme == "http", url.host == "127.0.0.1", url.port == port {
            decisionHandler(.allow)
            return
        }
        if navigationAction.targetFrame?.isMainFrame == false {
            decisionHandler(.cancel)
            return
        }
        if navigationAction.targetFrame?.isMainFrame == true {
            openExternalURL(url)
            decisionHandler(.cancel)
            return
        }
        // A new-window request is handled by createWebViewWith, which opens
        // only HTTP(S) URLs in the user's default browser.
        decisionHandler(.allow)
    }

    private func openExternalURL(_ url: URL) {
        guard let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme),
              url.host != nil,
              url.user == nil,
              url.password == nil else { return }
        NSWorkspace.shared.open(url)
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if let url = navigationAction.request.url {
            openExternalURL(url)
        }
        return nil
    }

    private func makeWindowChrome() -> NSView {
        let chrome = WindowChromeView(frame: .zero)
        let diameter: CGFloat = 11
        let top = (titlebarHeight - diameter) / 2
        let left: CGFloat = 13
        let gap: CGFloat = 19
        let buttons: [(NSColor, Selector)] = [
            (.systemRed, #selector(closeWindow)),
            (.systemYellow, #selector(minimizeWindow)),
            (.systemGreen, #selector(toggleWindowZoom))
        ]

        for (index, button) in buttons.enumerated() {
            let control = TrafficLightButton(color: button.0, target: self, action: button.1)
            control.frame = NSRect(
                x: left + CGFloat(index) * gap,
                y: top,
                width: diameter,
                height: diameter
            )
            chrome.addSubview(control)
        }
        return chrome
    }

    // MARK: - Menus

    private func buildMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        appMenu.addItem(withTitle: "关于 InfoStream", action: #selector(showAbout), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "打开数据目录", action: #selector(openDataFolder), keyEquivalent: "")
        appMenu.addItem(withTitle: "重新载入", action: #selector(reloadDashboard), keyEquivalent: "r")
        appMenu.addItem(withTitle: "关闭窗口", action: #selector(closeWindow), keyEquivalent: "w")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出 InfoStream", action: #selector(quit), keyEquivalent: "q")

        NSApp.mainMenu = mainMenu
    }

    @objc private func reloadDashboard() {
        webView?.reload()
    }

    @objc private func closeWindow() {
        window?.close()
    }

    @objc private func minimizeWindow() {
        window?.miniaturize(nil)
    }

    @objc private func toggleWindowZoom() {
        guard let window else { return }
        if let normalFrame = normalWindowFrame {
            window.setFrame(normalFrame, display: true, animate: true)
            normalWindowFrame = nil
            return
        }

        normalWindowFrame = window.frame
        let visibleFrame = window.screen?.visibleFrame
            ?? NSScreen.main?.visibleFrame
            ?? window.frame
        window.setFrame(visibleFrame.insetBy(dx: 8, dy: 8), display: true, animate: true)
    }

    @objc private func openDataFolder() {
        let folder = dataRoot
            ?? FileManager.default.homeDirectoryForCurrentUser
        NSWorkspace.shared.open(folder)
    }

    @objc private func showAbout() {
        let alert = NSAlert()
        alert.messageText = "InfoStream"
        alert.informativeText = "个人信息流工作台\n本地运行，数据保存在当前项目的 data 目录。"
        alert.addButton(withTitle: "知道了")
        alert.runModal()
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }

    private func showError(_ message: String) {
        DispatchQueue.main.async {
            let alert = NSAlert()
            alert.alertStyle = .warning
            alert.messageText = "InfoStream 无法启动"
            alert.informativeText = message
            alert.addButton(withTitle: "退出")
            alert.runModal()
            NSApp.terminate(nil)
        }
    }

    private func locateProjectRoot() -> URL? {
        let fileManager = FileManager.default

        if let configured = ProcessInfo.processInfo.environment["INFOSTREAM_ROOT"] {
            let url = URL(fileURLWithPath: configured, isDirectory: true)
            if fileManager.fileExists(atPath: url.appendingPathComponent("app.py").path) {
                return url
            }
        }

        // The development build lives at <project>/desktop/build/InfoStream.app.
        let bundledPath = Bundle.main.bundleURL
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
        if fileManager.fileExists(atPath: bundledPath.appendingPathComponent("app.py").path) {
            return bundledPath
        }

        return nil
    }

    private func prepareRuntime() -> Bool {
        let fileManager = FileManager.default

        if let projectRoot,
           fileManager.fileExists(atPath: projectRoot.appendingPathComponent("app.py").path) {
            let dataDirectory = projectRoot.appendingPathComponent("data", isDirectory: true)
            try? fileManager.createDirectory(at: dataDirectory, withIntermediateDirectories: true)
            serverRoot = projectRoot
            dataRoot = dataDirectory
            let environmentConfig = ProcessInfo.processInfo.environment["INFOSTREAM_CONFIG"]
            configurationURL = environmentConfig.map { URL(fileURLWithPath: $0).standardizedFileURL }
                ?? dataDirectory.appendingPathComponent("config.json")
            return true
        }

        guard let bundledServer = Bundle.main.resourceURL?.appendingPathComponent("server", isDirectory: true),
              fileManager.fileExists(atPath: bundledServer.appendingPathComponent("app.py").path),
              let applicationSupport = fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first else {
            return false
        }

        let dataDirectory = applicationSupport.appendingPathComponent("InfoStream", isDirectory: true)
        do {
            try fileManager.createDirectory(at: dataDirectory, withIntermediateDirectories: true)
            try fileManager.createDirectory(
                at: dataDirectory.appendingPathComponent("candidates", isDirectory: true),
                withIntermediateDirectories: true
            )
        } catch {
            return false
        }

        serverRoot = bundledServer
        dataRoot = dataDirectory
        let environmentConfig = ProcessInfo.processInfo.environment["INFOSTREAM_CONFIG"]
        if let environmentConfig {
            configurationURL = URL(fileURLWithPath: environmentConfig).standardizedFileURL
        } else {
            let userConfigURL = dataDirectory.appendingPathComponent("config.json")
            if !fileManager.fileExists(atPath: userConfigURL.path) {
                let bundledDefaults: [String: Any] = [
                    "paths": [
                        "database": dataDirectory.appendingPathComponent("infostream-live.db").path,
                        "feedback_log": dataDirectory.appendingPathComponent("feedback.md").path,
                        "candidate_dir": dataDirectory.appendingPathComponent("candidates", isDirectory: true).path,
                    ]
                ]
                do {
                    let data = try JSONSerialization.data(withJSONObject: bundledDefaults, options: [.prettyPrinted, .sortedKeys])
                    try data.write(to: userConfigURL, options: .atomic)
                } catch {
                    return false
                }
            }
            configurationURL = userConfigURL
        }
        return true
    }
}

let application = NSApplication.shared
let delegate = AppDelegate()
application.delegate = delegate
application.run()
