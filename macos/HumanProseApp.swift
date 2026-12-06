import Cocoa
import WebKit
import Darwin

final class AppDelegate: NSObject, NSApplicationDelegate, WKUIDelegate, WKScriptMessageHandler, WKNavigationDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var backendProcess: Process?
    var serverPort: UInt16 = 18421

    func resolveRepoRoot() -> String {
        let fm = FileManager.default
        if let envPath = ProcessInfo.processInfo.environment["HUMANPROSE_HOME"],
           fm.fileExists(atPath: envPath + "/app/server.py") {
            return envPath
        }
        if let plistPath = Bundle.main.object(forInfoDictionaryKey: "HumanProseRepoPath") as? String,
           fm.fileExists(atPath: plistPath + "/app/server.py") {
            return plistPath
        }
        let home = fm.homeDirectoryForCurrentUser.path
        let candidates = [
            home + "/humanprose-studio",
            home + "/.local/share/humanprose-studio",
            Bundle.main.bundlePath + "/Contents/Resources/repo"
        ]
        for path in candidates where fm.fileExists(atPath: path + "/app/server.py") {
            return path
        }
        return home + "/humanprose-studio"
    }

    func resolvePython(repoRoot: String) -> String {
        let fm = FileManager.default
        let candidates = [
            repoRoot + "/.venv/bin/python",
            repoRoot + "/.venv/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/usr/bin/python3"
        ]
        for bin in candidates where fm.isExecutableFile(atPath: bin) {
            return bin
        }
        return "/usr/bin/python3"
    }

    func findFreePort() -> UInt16 {
        let sock = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        if sock < 0 { return 18421 }
        defer { Darwin.close(sock) }
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        addr.sin_port = 0
        let res = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(sock, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        if res != 0 { return 18421 }
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        _ = withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.getsockname(sock, $0, &len)
            }
        }
        return UInt16(bigEndian: addr.sin_port)
    }

    func ensureOllama() {
        let sock = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        var reachable = false
        if sock >= 0 {
            var addr = sockaddr_in()
            addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
            addr.sin_family = sa_family_t(AF_INET)
            addr.sin_addr.s_addr = inet_addr("127.0.0.1")
            addr.sin_port = UInt16(11434).bigEndian
            let ok = withUnsafePointer(to: &addr) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    Darwin.connect(sock, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
            reachable = (ok == 0)
            Darwin.close(sock)
        }
        if reachable { return }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let candidates = [
            home + "/.local/bin/ollama",
            "/opt/homebrew/bin/ollama",
            "/usr/local/bin/ollama",
            "/Applications/Ollama.app/Contents/Resources/ollama"
        ]
        for bin in candidates where FileManager.default.isExecutableFile(atPath: bin) {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: bin)
            p.arguments = ["serve"]
            p.standardOutput = FileHandle.nullDevice
            p.standardError = FileHandle.nullDevice
            try? p.run()
            break
        }
    }

    func startBackend() {
        serverPort = findFreePort()
        let repoRoot = resolveRepoRoot()
        let pythonBin = resolvePython(repoRoot: repoRoot)
        let home = FileManager.default.homeDirectoryForCurrentUser.path

        let p = Process()
        p.executableURL = URL(fileURLWithPath: pythonBin)
        p.arguments = [
            repoRoot + "/app/server.py",
            "--host", "127.0.0.1",
            "--port", String(serverPort)
        ]
        var env = ProcessInfo.processInfo.environment
        let curPath = env["PATH"] ?? "/usr/bin:/bin"
        env["PATH"] = "\(home)/.local/bin:/opt/homebrew/bin:/usr/local/bin:" + curPath
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do {
            try p.run()
            backendProcess = p
        } catch {
            let alert = NSAlert()
            alert.messageText = "无法启动 HumanProse Studio 本地后端"
            alert.informativeText = "请先在仓库目录运行 ./scripts/setup.sh 完成 Python 虚拟环境初始化。\n\n\(error.localizedDescription)"
            alert.runModal()
        }
    }

    func waitForBackendAndLoad(attempt: Int = 0) {
        let url = URL(string: "http://127.0.0.1:\(serverPort)/api/health")!
        var req = URLRequest(url: url)
        req.timeoutInterval = 0.5
        URLSession.shared.dataTask(with: req) { [weak self] _, resp, _ in
            guard let self = self else { return }
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                DispatchQueue.main.async {
                    let appURL = URL(string: "http://127.0.0.1:\(self.serverPort)/")!
                    self.webView.load(URLRequest(url: appURL))
                }
            } else if attempt < 45 {
                DispatchQueue.global().asyncAfter(deadline: .now() + 0.15) {
                    self.waitForBackendAndLoad(attempt: attempt + 1)
                }
            } else {
                DispatchQueue.main.async {
                    let html = "<html><body style='font-family:-apple-system;padding:40px'><h2>本地服务启动超时</h2><p>请确认已在项目目录运行 <code>./scripts/setup.sh</code>。</p></body></html>"
                    self.webView.loadHTMLString(html, baseURL: nil)
                }
            }
        }.resume()
    }

    func buildMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于 HumanProse Studio", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "隐藏 HumanProse Studio", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "退出 HumanProse Studio", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        let winMenuItem = NSMenuItem()
        let winMenu = NSMenu(title: "窗口")
        winMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winMenuItem.submenu = winMenu
        mainMenu.addItem(winMenuItem)

        NSApp.mainMenu = mainMenu
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMainMenu()
        ensureOllama()
        startBackend()

        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "saveFile")
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")

        let frame = NSRect(x: 0, y: 0, width: 1320, height: 860)
        window = NSWindow(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "HumanProse Studio"
        window.minSize = NSSize(width: 980, height: 680)
        window.center()

        webView = WKWebView(frame: frame, configuration: config)
        webView.uiDelegate = self
        webView.navigationDelegate = self
        webView.autoresizingMask = [.width, .height]
        webView.loadHTMLString(
            "<html><body style='font-family:-apple-system;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:#f5f5f7;color:#6e6e73;font-size:15px'>正在启动 HumanProse Studio 本地引擎...</body></html>",
            baseURL: nil
        )

        window.contentView = webView
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        waitForBackendAndLoad()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let p = backendProcess, p.isRunning {
            p.terminate()
            p.waitUntilExit()
        }
    }

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { resp in
            completionHandler(resp == .OK ? panel.urls : nil)
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "saveFile",
              let body = message.body as? [String: Any],
              let filename = body["filename"] as? String,
              let b64 = body["content_b64"] as? String,
              let data = Data(base64Encoded: b64) else { return }

        let panel = NSSavePanel()
        panel.nameFieldStringValue = filename
        panel.canCreateDirectories = true
        panel.directoryURL = FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask).first
        panel.beginSheetModal(for: window) { [weak self] resp in
            guard resp == .OK, let url = panel.url else { return }
            do {
                try data.write(to: url, options: .atomic)
                let escaped = url.path.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "'", with: "\\'")
                self?.webView.evaluateJavaScript("window.__onNativeSaveDone && window.__onNativeSaveDone('\(escaped)')")
            } catch {
                let alert = NSAlert()
                alert.messageText = "保存文件失败"
                alert.informativeText = error.localizedDescription
                alert.runModal()
            }
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
