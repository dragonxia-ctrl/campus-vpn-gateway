import AppKit
import Foundation
import Network
import WebKit

struct Session: Decodable {
    let host: String
    let port: UInt16
    let secret: String
    let ready_ms: Int
}

struct Review: Decodable {
    let changes: [String]
}

struct Job: Decodable {
    let id: String
    let state: String
    let elapsed: String
}

struct Result: Decodable {
    let jobs: [Job]?
    let tls: String?
    let error: String?
}

@MainActor
final class Panel: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    var window: NSWindow!
    var page: WKWebView?
    var host = ""
    var bridge: Process?
    var input: Pipe?
    var responses: Pipe?
    var querying = false
    var progress: Timer?
    var queryStart = Date()
    var table: NSScrollView?
    var diagnostic = ""
    var opening = Date()
    var first = ""
    var changing = false
    var temporary = false
    let info = NSTextField(labelWithString: "正在检查网关…")
    let content = NSView()
    let note = NSTextField(wrappingLabelWithString: "")
    let root = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("campus-vpn-gateway")
    let baseline = Bundle.main.object(forInfoDictionaryKey: "CVGBaseline") as? String ?? "initial"
    let queueFirst = Bundle.main.object(forInfoDictionaryKey: "CVGQueueFirst") as? Bool ?? false

    func button(_ label: String, _ icon: String, _ action: Selector) -> NSButton {
        let b = NSButton(title: label, target: self, action: action)
        b.bezelStyle = .rounded
        b.image = NSImage(systemSymbolName: icon, accessibilityDescription: nil)
        b.imagePosition = .imageLeading
        b.imageHugsTitle = true
        return b
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let bar = NSMenu()
        let app = NSMenuItem()
        bar.addItem(app)
        let menu = NSMenu()
        menu.addItem(withTitle: "退出集群面板", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        app.submenu = menu
        let edit = NSMenuItem()
        bar.addItem(edit)
        let actions = NSMenu(title: "编辑")
        for (name, selector, key) in [("拷贝", "copy:", "c"), ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            actions.addItem(withTitle: name, action: NSSelectorFromString(selector), keyEquivalent: key)
        }
        edit.submenu = actions
        NSApp.mainMenu = bar
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1150, height: 780),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "集群面板"
        window.minSize = NSSize(width: 1000, height: 500)
        window.isReleasedWhenClosed = false
        let refresh = button("作业网页", "globe", #selector(reloadPage))
        let jobs = button("我的队列", "list.bullet.rectangle", #selector(myQueue))
        (queueFirst ? jobs : refresh).keyEquivalent = "r"
        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let header = NSStackView(views: [
            refresh, button("重新连接", "arrow.clockwise", #selector(reconnect)),
            button("备用网页", "macwindow", #selector(fallback)), spacer,
            button("启动网关", "play.fill", #selector(startGateway)),
            button("aTrust 登录", "lock.shield", #selector(login)),
            button("停止网关", "power", #selector(stopGateway))])
        if Bundle.main.url(forResource: "CampusLogin", withExtension: "command") != nil {
            header.insertArrangedSubview(button("统一认证", "qrcode", #selector(campusLogin)), at: 6)
        }
        header.insertArrangedSubview(jobs, at: 0)
        header.spacing = 7
        let footer = NSTextField(labelWithString: "关闭窗口只退出面板，保留 VPN")
        footer.textColor = .secondaryLabelColor
        info.font = .monospacedSystemFont(ofSize: 12, weight: .medium)
        info.lineBreakMode = .byTruncatingTail
        let bottom = NSStackView(views: [info, NSView(), footer])
        let view = window.contentView!
        for v in [header, content, bottom] {
            v.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(v)
        }
        note.alignment = .center
        note.font = .systemFont(ofSize: 17, weight: .medium)
        note.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(note)
        content.wantsLayer = true
        content.layer?.backgroundColor = NSColor.textBackgroundColor.cgColor
        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: view.topAnchor, constant: 11),
            header.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            header.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            content.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 10),
            content.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            content.bottomAnchor.constraint(equalTo: bottom.topAnchor, constant: -9),
            bottom.leadingAnchor.constraint(equalTo: header.leadingAnchor),
            bottom.trailingAnchor.constraint(equalTo: header.trailingAnchor),
            bottom.bottomAnchor.constraint(equalTo: view.bottomAnchor, constant: -9),
            note.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            note.centerYAnchor.constraint(equalTo: content.centerYAnchor),
            note.widthAnchor.constraint(equalToConstant: 620)
        ])
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        reconnect()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) { disconnect() }

    func command(_ tool: String, _ args: [String]) -> Process {
        let p = Process()
        p.executableURL = root.appendingPathComponent(".venv/bin/" + tool)
        p.arguments = args
        p.currentDirectoryURL = root
        p.environment = [
            "HOME": NSHomeDirectory(), "USER": NSUserName(),
            "PATH": "/Applications/Docker.app/Contents/Resources/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8"
        ]
        // Only the local OpenSSH client needs agent access. No forwarding or mount.
        if tool == "python", let socket = ProcessInfo.processInfo.environment["SSH_AUTH_SOCK"],
           socket.hasPrefix("/") {
            p.environment?["SSH_AUTH_SOCK"] = socket
        }
        p.standardError = FileHandle.nullDevice
        p.standardOutput = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        return p
    }

    func disconnect() {
        bridge = nil
        try? input?.fileHandleForWriting.close()
        input = nil
        responses = nil
        stopProgress()
        querying = false
        diagnostic = ""
        table?.removeFromSuperview()
        table = nil
        page?.navigationDelegate = nil
        page?.stopLoading()
        page?.removeFromSuperview()
        page = nil
        host = ""
    }

    func explain(_ message: String) {
        note.stringValue = message
        info.stringValue = message.components(separatedBy: "\n").first ?? message
    }

    @objc func reconnect() { openPanel(start: false) }

    func openPanel(start: Bool) {
        if changing { return }
        disconnect()
        temporary = false
        explain("正在检查 Mac 网络基线和校园 VPN 路由…")
        let p = command("python", ["-I", "-B", "scripts/panel_bridge.py", baseline] + (start ? ["--start"] : []))
        let output = Pipe()
        responses = output
        let pipe = Pipe()
        p.standardOutput = output
        p.standardInput = pipe
        input = pipe
        bridge = p
        p.terminationHandler = { [weak self] child in
            DispatchQueue.main.async {
                guard let self = self, child === self.bridge else { return }
                self.disconnect()
                switch child.terminationStatus {
                case 3: self.explain("Mac 网络和登录前基线不一致或无法读取。\n请检查外层 VPN 节点、Wi-Fi 和原基线。面板已停止连接。")
                case 4: self.explain("没有找到校园 VPN 路由。\n请点「aTrust 登录」，登录后点「重新连接」。")
                case 5: self.explain("网关已停止。请点「启动网关」，然后点「aTrust 登录」。")
                case 6: self.explain("无法核对网关。请确认 Docker Desktop 已启动，稍后点「重新连接」。")
                case 8: self.explain("已取消。登录前基线没有改动。")
                default: self.explain("连接已结束。请检查 Docker Desktop 和本机网关配置。")
                }
            }
        }
        do {
            try p.run()
            readBridge(p, output)
        } catch {
            disconnect()
            explain("无法运行本机网关。请检查项目与虚拟环境。")
        }
    }

    func readBridge(_ p: Process, _ output: Pipe) {
        DispatchQueue.global().async { [weak self] in
            var data = Data()
            while data.count < 131072 {
                let part = output.fileHandleForReading.availableData
                if part.isEmpty { break }
                data.append(part)
                if data.contains(10) { break }
            }
            let session = try? JSONDecoder().decode(Session.self, from: data)
            let review = try? JSONDecoder().decode(Review.self, from: data)
            let reply = try? JSONDecoder().decode(Result.self, from: data)
            DispatchQueue.main.async {
                guard let self = self, self.bridge === p else { return }
                if let session = session { self.show(session); return }
                if self.querying {
                    self.querying = false
                    self.stopProgress()
                    if let tls = reply?.tls {
                        let reasons = [
                            "certificate-18": "自签名证书",
                            "certificate-19": "证书链含未受信任的自签名证书",
                            "certificate-20": "缺少可信签发机构或中间证书",
                            "certificate-21": "无法验证证书链",
                            "certificate-64": "证书未覆盖此 IP",
                            "certificate-10": "证书已过期",
                            "certificate-9": "证书还未生效",
                            "stream-closed": "网关转发连接提前关闭",
                            "protocol": "TLS 握手未完成",
                            "verified": "独立 TLS 校验通过，需核对 WebKit 策略"
                        ]
                        self.diagnostic += " · " + (reasons[tls] ?? "无法完成校验") + " (\(tls))"
                        self.explain(self.diagnostic + "\n未放宽证书校验。点左上角「我的队列」通过 SSH 查看自己的作业。")
                    } else if let rows = reply?.jobs {
                        self.displayJobs(rows)
                    } else {
                        self.queueFailed(reply?.error ?? "ssh")
                    }
                    return
                }
                guard let review = review, !self.temporary else { return }
                let names = ["inet": "IPv4 路由", "inet6": "IPv6 路由", "dns": "DNS", "proxy": "系统代理"]
                let fields = review.changes.compactMap { names[$0] }.joined(separator: "、")
                let dialog = NSAlert()
                dialog.messageText = "网络已变化（" + fields + "）"
                dialog.informativeText = "仅在确认外层 VPN 或 Wi-Fi 变化符合预期、外网正常时继续。这次仅从现在开始检查网络，不覆盖原基线。原因不明请取消。"
                dialog.addButton(withTitle: "取消")
                dialog.addButton(withTitle: "仅本次使用当前网络")
                let allowed = dialog.runModal() == .alertSecondButtonReturn
                guard self.bridge === p else { return }
                if !allowed {
                    self.disconnect()
                    self.explain("已取消。登录前基线没有改动。")
                    return
                }
                self.temporary = true
                try? self.input?.fileHandleForWriting.write(contentsOf: Data("USE-ONCE\n".utf8))
                self.readBridge(p, output)
            }
        }
    }

    func show(_ session: Session) {
        guard IPv4Address(session.host) != nil, session.port >= 1024,
              session.secret.utf8.count == 64, let port = NWEndpoint.Port(rawValue: session.port) else {
            disconnect()
            explain("连接参数不完整，已停止。")
            return
        }
        host = session.host
        let config = WKWebViewConfiguration()
        let data = WKWebsiteDataStore.nonPersistent()
        var proxy = ProxyConfiguration(httpCONNECTProxy: .hostPort(host: "127.0.0.1", port: port))
        proxy.allowFailover = false
        proxy.applyCredential(username: "panel", password: session.secret)
        data.proxyConfigurations = [proxy]
        config.websiteDataStore = data
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let v = WKWebView(frame: content.bounds, configuration: config)
        v.autoresizingMask = [.width, .height]
        v.navigationDelegate = self
        content.addSubview(v)
        page = v
        if queueFirst {
            myQueue()
            return
        }
        reloadPage()
        info.stringValue = "网关就绪 \(session.ready_ms) ms    正在加载作业页…"
    }

    func request(_ action: String) {
        guard !querying, let p = bridge, let output = responses, let channel = input else { return }
        querying = true
        do {
            try channel.fileHandleForWriting.write(contentsOf: Data((action + "\n").utf8))
            readBridge(p, output)
        } catch {
            querying = false
            stopProgress()
            explain("连接已关闭。请点「重新连接」。")
        }
    }

    @objc func myQueue() {
        guard !querying, let page = page else { return }
        page.isHidden = true
        page.stopLoading()
        table?.removeFromSuperview()
        table = nil
        queryStart = Date()
        updateProgress()
        progress = Timer.scheduledTimer(timeInterval: 1, target: self, selector: #selector(updateProgress),
                                        userInfo: nil, repeats: true)
        request("jobs")
    }

    @objc func updateProgress() {
        let seconds = Int(-queryStart.timeIntervalSinceNow)
        explain("正在查询我的 Slurm 队列…   \(seconds) 秒\n首次连接可能需要几十秒，无需重复点击。")
    }

    func stopProgress() {
        progress?.invalidate()
        progress = nil
    }

    func queueFailed(_ code: String) {
        let hints = [
            "ssh-timeout": "SSH 连接超时。请确认 aTrust 在线，稍后点「我的队列」重试。",
            "slurm-timeout": "SSH 已连通，等待 Slurm 返回超时。稍后点「我的队列」重试。",
            "host-key": "无法验证集群主机密钥。请先向管理员核对主机身份，保留现有密钥记录。",
            "auth": "SSH 身份验证未通过。请确认本机已解锁所配置的密钥，并核对账号。",
            "agent": "本机 SSH 代理未能签名。请检查密钥是否已解锁。",
            "ssh-local": "无法运行本机 SSH 客户端。",
            "ssh-connect": "没有收到集群 SSH 响应。请核对 aTrust 登录状态和集群连通性。",
            "slurm": "集群没有正常返回队列。请确认 Slurm 可用及账号有查询权限。"
        ]
        let message = hints[code] ?? "SSH 会话未完成。请核对校园 VPN 和集群状态。"
        explain("队列查询失败（\(code)）\n" + message)
    }

    func displayJobs(_ rows: [Job]) {
        let scroll = NSTextView.scrollableTextView()
        scroll.frame = content.bounds
        scroll.autoresizingMask = [.width, .height]
        guard let text = scroll.documentView as? NSTextView else { return }
        text.isEditable = false
        text.isSelectable = true
        text.textContainerInset = NSSize(width: 46, height: 36)
        text.font = .monospacedSystemFont(ofSize: 16, weight: .regular)
        text.textColor = .labelColor
        func cell(_ field: String, _ width: Int) -> String {
            let safe = String(field.filter { $0.isASCII && !$0.isNewline && !$0.isWhitespace })
            return safe + String(repeating: " ", count: max(2, width - safe.count))
        }
        let time = DateFormatter.localizedString(from: Date(), dateStyle: .none, timeStyle: .medium)
        var body = "我的 Slurm 队列     ·     \(time)     ·     点击「我的队列」刷新\n\n"
        if rows.isEmpty {
            body += "队列查询成功，当前没有排队或运行中的作业。\n已结束的作业不会显示在这里。"
        } else {
            body += "作业编号                    状态                    已运行时间\n"
            body += String(repeating: "─", count: 70) + "\n"
            for row in rows {
                body += cell(row.id, 28) + cell(row.state, 24) + cell(row.elapsed, 18) + "\n\n"
            }
        }
        text.string = body
        content.addSubview(scroll)
        table = scroll
        let seconds = String(format: "%.1f", -queryStart.timeIntervalSinceNow)
        info.stringValue = "SSH 已核验  ·  查询耗时 \(seconds) 秒  ·  当前显示 \(rows.count) 条（最多 100 条）   " + diagnostic
    }

    @objc func reloadPage() {
        if querying { return }
        table?.removeFromSuperview()
        table = nil
        diagnostic = ""
        guard let page = page, let url = URL(string: "https://\(host)/jobs") else {
            reconnect()
            return
        }
        page.isHidden = false
        first = ""
        opening = Date()
        info.stringValue = "正在加载作业页…"
        page.load(URLRequest(url: url, timeoutInterval: 30))
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard webView === page, let url = navigationAction.request.url,
              url.scheme == "https", url.host == host, (url.port ?? 443) == 443,
              url.user == nil, url.password == nil, navigationAction.targetFrame != nil else {
            info.stringValue = "已阻止站外跳转或新窗口。学校统一登录可用「备用网页」。"
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        opening = Date()
        first = ""
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        first = "开始显示 \(Int(-opening.timeIntervalSinceNow * 1000)) ms    "
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        info.stringValue = first + "页面加载 \(Int(-opening.timeIntervalSinceNow * 1000)) ms    ·    " +
            (temporary ? "本次网络记录" : "登录前基线")
    }

    func failed(_ error: Error) {
        guard !querying, table == nil else { return }
        let code = (error as NSError).code
        if code == NSURLErrorCancelled || code == 102 { return }
        page?.isHidden = true
        if (-1206 ... -1200).contains(code) {
            diagnostic = "网页安全连接失败 \(code)"
            explain(diagnostic + "\n正在独立验证证书，不会发送网页登录信息…")
            request("tls")
        } else {
            explain("页面没有加载完成（\(code)）。\n请检查 aTrust 登录状态，或点「备用网页」打开隔离 Firefox。")
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) { failed(error) }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        failed(error)
    }

    @objc func fallback() {
        if let file = Bundle.main.url(forResource: "Fallback", withExtension: "command") {
            NSWorkspace.shared.open(file)
        }
    }
    @objc func login() { NSWorkspace.shared.open(root.appendingPathComponent("login.command")) }
    @objc func campusLogin() {
        if let file = Bundle.main.url(forResource: "CampusLogin", withExtension: "command") {
            NSWorkspace.shared.open(file)
        }
    }
    @objc func startGateway() { openPanel(start: true) }
    @objc func stopGateway() {
        if changing { return }
        let a = NSAlert()
        a.messageText = "停止校园 VPN 网关？"
        a.informativeText = "会中断通过该网关的 SSH 和网页连接。只想关闭面板时，点取消再关窗口即可。"
        a.addButton(withTitle: "取消")
        a.addButton(withTitle: "停止网关")
        if a.runModal() == .alertSecondButtonReturn { stopConfirmed() }
    }

    func stopConfirmed() {
        if changing { return }
        changing = true
        disconnect()
        explain("正在请求网关正常停止…")
        let p = command("cvg", ["stop", "--confirm"])
        p.terminationHandler = { [weak self] child in
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.changing = false
                if child.terminationStatus != 0 {
                    self.explain("未能完成操作。请检查 Docker、网关状态及网络基线。")
                } else {
                    self.explain("网关已停止。下次可点「启动网关」。")
                }
            }
        }
        do { try p.run() } catch {
            changing = false
            explain("无法执行网关命令。")
        }
    }
}

@main
struct Main {
    @MainActor static func main() {
        let application = NSApplication.shared
        let controller = Panel()
        application.setActivationPolicy(.regular)
        application.delegate = controller
        withExtendedLifetime(controller) { application.run() }
    }
}
