import AppKit
import Foundation
import Network
import SystemConfiguration
import WebKit

struct Session: Decodable {
    let host: String
    let port: UInt16
    let secret: String
    let ready_ms: Int
}

struct Review: Decodable {
    let changes: [String]
    let first: Bool?
    let canSave: Bool?
}

struct Offline: Decodable {
    let offline: String
}

struct NetworkReady: Decodable {
    let networkReady: Bool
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
    let retried: Bool?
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
    var queuePortTimeout = false
    var checkingBeforeLoad = false
    var pendingPage: WKNavigation?
    var opening = Date()
    var first = ""
    var changing = false
    var temporary = false
    var resumeOnWake = false
    var reviewAlert: NSAlert?
    var networkStore: SCDynamicStore?
    var networkCheck: DispatchWorkItem?
    var loginPane: LoginPane?
    var controls: [NSButton] = []
    var connectedControls: [NSButton] = []
    var signInButton: NSButton!
    var loginNotice = ""
    let userEvents = DispatchQueue(label: "campus.display.input")
    let school = Bundle.main.object(forInfoDictionaryKey: "CVGSchool") as? String ?? "-"
    let tuna = Bundle.main.object(forInfoDictionaryKey: "CVGTuna") as? Bool ?? false
    let info = NSTextField(labelWithString: "正在检查网关…")
    let content = NSView()
    let note = NSTextField(wrappingLabelWithString: "")
    let root = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("campus-vpn-gateway")
    let baseline = Bundle.main.object(forInfoDictionaryKey: "CVGBaseline") as? String ?? "initial"
    let queueFirst = Bundle.main.object(forInfoDictionaryKey: "CVGQueueFirst") as? Bool ?? false
    let outerVPN = Bundle.main.object(forInfoDictionaryKey: "CVGOuterVPN") as? Bool ?? false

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
        let retry = button("重新连接", "arrow.clockwise", #selector(reconnect))
        let more = button("更多", "ellipsis.circle", #selector(moreOptions(_:)))
        signInButton = button("统一认证", "lock.shield.fill", #selector(campusLogin))
        signInButton.bezelColor = .controlAccentColor
        signInButton.isEnabled = false
        controls = [jobs, refresh, retry, signInButton, more]
        connectedControls = [jobs, refresh]
        let header = NSStackView(views: [jobs, refresh, retry, spacer, signInButton, more])
        header.spacing = 10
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
        if outerVPN {
            let center = NSWorkspace.shared.notificationCenter
            center.addObserver(self, selector: #selector(willSleep(_:)),
                               name: NSWorkspace.willSleepNotification, object: nil)
            center.addObserver(self, selector: #selector(didWake(_:)),
                               name: NSWorkspace.didWakeNotification, object: nil)
            watchNetwork()
        }
        reconnect()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) {
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        if let store = networkStore { SCDynamicStoreSetDispatchQueue(store, nil) }
        disconnect()
    }

    @objc func willSleep(_ notification: Notification) {
        guard !changing, bridge != nil else { return }
        resumeOnWake = true
        disconnect()
        explain("Mac 即将休眠，面板已暂停。唤醒后会重新检查网络。")
    }

    @objc func didWake(_ notification: Notification) {
        guard resumeOnWake, !changing else { return }
        reconnect()
    }

    func watchNetwork() {
        // Notifications only request a fresh comparison. Periodic and per-action
        // checks in the bridge still apply if a notification is missed.
        let keys = ["State:/Network/Global/IPv4", "State:/Network/Global/IPv6",
                    "State:/Network/Global/DNS", "State:/Network/Global/Proxies"]
        let patterns = ["State:/Network/Service/[^/]+/(IPv4|IPv6|DNS|VPN)",
                        "State:/Network/Interface/en[0-9]+/Link"]
        guard let store = SCDynamicStoreCreate(nil, "CampusPanel" as CFString, { _, _, _ in
            DispatchQueue.main.async { (NSApp.delegate as? Panel)?.networkChanged() }
        }, nil), SCDynamicStoreSetNotificationKeys(store, keys as CFArray, patterns as CFArray),
            SCDynamicStoreSetDispatchQueue(store, .main) else { return }
        networkStore = store
    }

    func networkChanged() {
        guard let current = bridge, !changing else { return }
        networkCheck?.cancel()
        let task = DispatchWorkItem { [weak self] in
            guard let self, self.bridge === current, !self.changing else { return }
            if self.reviewAlert != nil {
                // Never leave a stale approval sheet over a different network.
                self.reconnect()
            } else if self.loginPane == nil, !self.querying, self.signInButton.isEnabled {
                // No reply on success. A mismatch closes the old bridge (exit 9).
                try? self.input?.fileHandleForWriting.write(contentsOf: Data("recheck\n".utf8))
            }
        }
        networkCheck = task
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(350), execute: task)
    }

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
        networkCheck?.cancel()
        networkCheck = nil
        bridge = nil
        if let alert = reviewAlert {
            reviewAlert = nil
            window.endSheet(alert.window, returnCode: .cancel)
        }
        loginPane?.removeFromSuperview()
        loginPane = nil
        controls.forEach { $0.isEnabled = true }
        connectedControls.forEach { $0.isEnabled = false }
        loginNotice = ""
        signInButton.isEnabled = false
        signInButton.title = school == "-" ? "校园登录" : "统一认证"
        try? input?.fileHandleForWriting.close()
        input = nil
        responses = nil
        stopProgress()
        querying = false
        diagnostic = ""
        queuePortTimeout = false
        checkingBeforeLoad = false
        pendingPage = nil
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
        resumeOnWake = false
        disconnect()
        temporary = false
        explain(outerVPN ?
            "正在等待网络和外层 VPN 稳定…\n请连接 Wi-Fi、热点或网线，并在系统设置中连上外层 VPN。面板会自动恢复。" :
            "正在检查 Mac 网络基线和校园 VPN 路由…")
        var args = ["-I", "-B", "scripts/panel_bridge.py", baseline]
        if start { args.append("--start") }
        if outerVPN { args.append("--outer-vpn") }
        args += ["--inline", school, tuna ? "tuna" : "debian"]
        let p = command("python", args)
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
                case 4, 5: self.explain("校园 VPN 尚未就绪，请点「重新连接」。")
                case 6: self.explain("无法核对网关。请确认 Docker Desktop 已启动，稍后点「重新连接」。")
                case 8: self.explain("已取消。登录前基线没有改动。")
                case 9 where self.outerVPN: self.reconnect()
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
            let offline = try? JSONDecoder().decode(Offline.self, from: data)
            let review = try? JSONDecoder().decode(Review.self, from: data)
            let reply = try? JSONDecoder().decode(Result.self, from: data)
            let ready = try? JSONDecoder().decode(NetworkReady.self, from: data)
            DispatchQueue.main.async {
                guard let self = self, self.bridge === p else { return }
                if ready?.networkReady == true, self.outerVPN {
                    self.explain("当前网络和外层 VPN 已核对，正在检查 Docker 和校园 VPN…")
                    try? self.input?.fileHandleForWriting.write(contentsOf: Data("CHECK\n".utf8))
                    self.readBridge(p, output)
                    return
                }
                if let session = session { self.show(session); return }
                if let offline = offline {
                    let stopped = offline.offline == "stopped"
                    let label = stopped ? "启动并登录" : (self.school == "-" ? "校园登录" : "统一认证")
                    self.signInButton.title = label
                    self.signInButton.isEnabled = true
                    self.explain(self.loginNotice.isEmpty ?
                        (stopped ? "校园网关已停止" : "请先登录校园 VPN") + "\n点右上角「" + label + "」，在本窗口完成登录。" :
                        self.loginNotice)
                    self.loginNotice = ""
                    return
                }
                if self.querying {
                    self.querying = false
                    self.signInButton.isEnabled = true
                    self.stopProgress()
                    if let tls = reply?.tls {
                        self.showTLS(tls)
                    } else if let rows = reply?.jobs {
                        self.displayJobs(rows, retried: reply?.retried == true)
                    } else {
                        self.queueFailed(reply?.error ?? "ssh")
                    }
                    return
                }
                guard let review = review, !self.temporary else { return }
                let names = ["inet": "IPv4 路由", "inet6": "IPv6 路由", "dns": "DNS",
                             "proxy": "系统代理", "vpn": "外层 VPN 服务或服务器",
                             "uplink": "物理网络或网关"]
                let fields = review.changes.compactMap { names[$0] }.joined(separator: "、")
                let dialog = NSAlert()
                let canSave = self.outerVPN && review.canSave == true
                let unidentified = review.changes.contains("unidentified")
                dialog.messageText = unidentified ? "无法确认当前网络的网关" :
                    (review.first == true ? "记住当前网络和外层 VPN？" :
                        (review.changes.contains("uplink") ? "检测到新的物理网络" : "网络已变化"))
                let reference = review.first == true ? "登录前基线" : "已记住的网络"
                var difference = unidentified ? "网关标识缺失或不一致，无法长期记住此网络。" : ""
                if !fields.isEmpty {
                    difference += "与" + (self.outerVPN ? reference : "登录前基线") +
                        "相比，变化涉及" + fields + "。"
                } else if !unidentified {
                    difference = "当前路由、DNS 和代理与登录前基线一致。"
                }
                dialog.informativeText = difference + "\n请核对当前网络和外层 VPN，确认外网正常。原因不明请取消。\n" +
                    (canSave ? "记住后，回到此网络或重新分配局域网地址时可自动恢复。仅在本机保存摘要。" :
                     "仅本次使用，不改原基线。")
                dialog.addButton(withTitle: "取消")
                if canSave { dialog.addButton(withTitle: "记住此网络并继续") }
                dialog.addButton(withTitle: "仅本次使用当前网络")
                self.reviewAlert = dialog
                dialog.beginSheetModal(for: self.window) { [weak self] answer in
                    guard let self = self, self.bridge === p else { return }
                    self.reviewAlert = nil
                    let remember = canSave && answer == .alertSecondButtonReturn
                    let once = answer == (canSave ? .alertThirdButtonReturn : .alertSecondButtonReturn)
                    guard remember || once else {
                        self.disconnect()
                        self.explain("已取消。登录前基线没有改动。")
                        return
                    }
                    self.temporary = once
                    self.explain("正在核对校园网关和 VPN 路由…")
                    let command = remember ? "REMEMBER\n" : "USE-ONCE\n"
                    try? self.input?.fileHandleForWriting.write(contentsOf: Data(command.utf8))
                    self.readBridge(p, output)
                }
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
        connectedControls.forEach { $0.isEnabled = true }
        signInButton.isEnabled = true
        signInButton.title = school == "-" ? "校园登录" : "统一认证"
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
        if !loginNotice.isEmpty {
            v.isHidden = true
            explain(loginNotice)
            loginNotice = ""
            return
        }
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
        signInButton.isEnabled = false
        do {
            try channel.fileHandleForWriting.write(contentsOf: Data((action + "\n").utf8))
            readBridge(p, output)
        } catch {
            querying = false
            signInButton.isEnabled = true
            stopProgress()
            explain("连接已关闭。请点「重新连接」。")
        }
    }

    @objc func myQueue() {
        guard !querying, loginPane == nil, let page = page else { return }
        stopProgress()
        pendingPage = nil
        queuePortTimeout = false
        diagnostic = ""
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
        if pendingPage != nil {
            let seconds = Int(-opening.timeIntervalSinceNow)
            if seconds >= 15 {
                checkWeb("等待网页首个响应超时")
            } else {
                explain("正在等待作业网页响应…   \(seconds) 秒\n等候 15 秒后会自动检查 HTTPS 连接。")
            }
            return
        }
        let seconds = Int(-queryStart.timeIntervalSinceNow)
        explain("正在查询我的 Slurm 队列…   \(seconds) 秒\n如果网关连接端口超时，面板会自动重试一次。")
    }

    func stopProgress() {
        progress?.invalidate()
        progress = nil
    }

    func queueFailed(_ code: String) {
        queuePortTimeout = code == "tcp-timeout"
        let hints = [
            "tcp-timeout": "校园隧道两次连接集群 22 端口均超时，尚未进行身份验证。\n可点「作业网页」检查 HTTPS 连接，遇到证书警告请停止。",
            "ssh-timeout": "等待集群的 SSH 初始响应超时。VPN 在线时也可能发生，稍后可重试。",
            "ssh-handshake-timeout": "已收到集群响应，SSH 握手未能及时完成。稍后可重试。",
            "ssh-auth-timeout": "已连到集群，SSH 身份验证超时。请检查本机密钥或钥匙串提示。",
            "ssh-channel-timeout": "身份验证成功，集群尚未打开命令通道。稍后可重试。",
            "slurm-timeout": "队列命令已发送，等待结果超时。稍后点「我的队列」刷新。",
            "ssh-refused": "SSH 端口拒绝连接。请核对集群登录服务是否可用。",
            "ssh-unreachable": "网关暂时无法到达集群。请核对校园 VPN 路由和集群网络。",
            "ssh-reset": "SSH 连接被重置。请稍后点「我的队列」重试。",
            "ssh-closed": "SSH 连接提前关闭。请检查集群登录服务和网关状态。",
            "host-key": "无法验证集群主机密钥。请先向管理员核对主机身份，保留现有密钥记录。",
            "auth": "SSH 身份验证未通过。请确认本机已解锁所配置的密钥，并核对账号。",
            "agent": "本机 SSH 代理未能签名。请检查密钥是否已解锁。",
            "ssh-local": "无法运行本机 SSH 客户端。",
            "ssh-connect": "没有收到集群 SSH 响应。请核对 aTrust 登录状态和集群连通性。",
            "slurm": "集群没有正常返回队列。请确认 Slurm 可用及账号有查询权限。"
        ]
        let message = hints[code] ?? "SSH 会话未完成。请核对校园 VPN 和集群状态。"
        let seconds = String(format: "%.1f", -queryStart.timeIntervalSinceNow)
        explain("队列查询失败（\(code)） · \(seconds) 秒\n" + message)
    }

    func displayJobs(_ rows: [Job], retried: Bool) {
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
        note.stringValue = ""
        content.addSubview(scroll)
        table = scroll
        let seconds = String(format: "%.1f", -queryStart.timeIntervalSinceNow)
        let connection = retried ? "重试成功，SSH 已核验" : "SSH 已核验"
        info.stringValue = "\(connection)  ·  查询耗时 \(seconds) 秒  ·  当前显示 \(rows.count) 条（最多 100 条）"
    }

    @objc func reloadPage() {
        if querying || loginPane != nil { return }
        table?.removeFromSuperview()
        table = nil
        diagnostic = ""
        if queuePortTimeout, page != nil {
            checkWeb("上次队列查询连接 22 端口超时", beforeLoad: true)
            return
        }
        loadJobsPage()
    }

    func checkWeb(_ reason: String, beforeLoad: Bool = false) {
        stopProgress()
        pendingPage = nil
        page?.isHidden = true
        page?.stopLoading()
        checkingBeforeLoad = beforeLoad
        diagnostic = reason
        explain(reason + "\n正在检查 443 端口和 HTTPS 证书，约 15 秒。不会发送网页登录信息。")
        request("tls")
    }

    func showTLS(_ code: String) {
        let beforeLoad = checkingBeforeLoad
        checkingBeforeLoad = false
        if beforeLoad && code == "verified" {
            queuePortTimeout = false
            diagnostic = ""
            loadJobsPage()
            return
        }
        let reasons = [
            "certificate-18": "自签名证书",
            "certificate-19": "证书链含未受信任的自签名证书",
            "certificate-20": "缺少可信签发机构或中间证书",
            "certificate-21": "无法验证证书链",
            "certificate-64": "证书未覆盖此 IP",
            "certificate-10": "证书已过期",
            "certificate-9": "证书还未生效",
            "tcp-timeout": "连接网页 443 端口超时",
            "tcp-refused": "网页 443 端口拒绝连接",
            "tcp-unreachable": "网关无法到达网页服务器",
            "check-timeout": "未能在 15 秒内完成 HTTPS 检查",
            "stream-closed": "网关转发连接提前关闭",
            "protocol": "TLS 握手未完成",
            "verified": "独立 TLS 校验通过，但网页加载失败"
        ]
        let hint: String
        if code.hasPrefix("certificate-") {
            hint = "443 端口有响应，证书未通过校验。请向管理员核对网址与证书。"
        } else if code == "tcp-timeout" && beforeLoad {
            hint = "两个端口均超时。请核对 aTrust 会话及集群可用性，无需修改 SSH 密钥。"
        } else {
            hint = "请核对校园 VPN 和作业网页状态，可点「我的队列」单独查询 SSH。"
        }
        diagnostic += " · " + (reasons[code] ?? "无法完成校验") + " (\(code))"
        explain(diagnostic + "\n" + hint)
    }

    func loadJobsPage() {
        guard let page = page, let url = URL(string: "https://\(host)/jobs") else {
            reconnect()
            return
        }
        stopProgress()
        page.isHidden = true
        pendingPage = nil
        page.stopLoading()
        first = ""
        opening = Date()
        pendingPage = page.load(URLRequest(url: url, timeoutInterval: 30))
        guard pendingPage != nil else {
            explain("无法开始加载作业网页，请点「重新连接」。")
            return
        }
        updateProgress()
        progress = Timer.scheduledTimer(timeInterval: 1, target: self, selector: #selector(updateProgress),
                                        userInfo: nil, repeats: true)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard webView === page, let url = navigationAction.request.url,
              url.scheme == "https", url.host == host, (url.port ?? 443) == 443,
              url.user == nil, url.password == nil, navigationAction.targetFrame != nil else {
            info.stringValue = "已阻止站外跳转或新窗口。可在「更多」中打开「备用作业网页」。"
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        guard webView === page, !webView.isHidden else { return }
        opening = Date()
        first = ""
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        guard webView === page, !querying, table == nil else { return }
        if webView.isHidden {
            guard let pendingPage = pendingPage, pendingPage === navigation else { return }
            self.pendingPage = nil
            stopProgress()
            webView.isHidden = false
        }
        first = "开始显示 \(Int(-opening.timeIntervalSinceNow * 1000)) ms    "
        info.stringValue = first + "正在加载页面内容…"
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView === page, !webView.isHidden else { return }
        info.stringValue = first + "页面加载 \(Int(-opening.timeIntervalSinceNow * 1000)) ms    ·    " +
            (temporary ? "本次网络记录" : (outerVPN ? "已记住的网络" : "登录前基线"))
    }

    func failed(_ webView: WKWebView, _ navigation: WKNavigation?, _ error: Error) {
        guard webView === page, !querying, table == nil else { return }
        if webView.isHidden {
            guard let pendingPage = pendingPage, pendingPage === navigation else { return }
            self.pendingPage = nil
            stopProgress()
        }
        let code = (error as NSError).code
        if code == NSURLErrorCancelled || code == 102 {
            if webView.isHidden { explain("网页加载已取消或跳转已被阻止。请核对学校登录方式。") }
            return
        }
        page?.isHidden = true
        if (-1206 ... -1200).contains(code) {
            checkWeb("网页安全连接失败 \(code)")
        } else if [NSURLErrorTimedOut, NSURLErrorCannotConnectToHost, NSURLErrorNetworkConnectionLost].contains(code) {
            checkWeb("网页连接失败 \(code)")
        } else {
            explain("页面没有加载完成（\(code)）。\n请检查校园 VPN 登录状态，或点「更多 → 备用作业网页」。")
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) { failed(webView, navigation, error) }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        failed(webView, navigation, error)
    }

    @objc func fallback() {
        if let file = Bundle.main.url(forResource: "Fallback", withExtension: "command") {
            NSWorkspace.shared.open(file)
        }
    }
    @objc func login() { NSWorkspace.shared.open(root.appendingPathComponent("login.command")) }
    @objc func legacyLogin() {
        if let file = Bundle.main.url(forResource: "CampusLogin", withExtension: "command") {
            NSWorkspace.shared.open(file)
        }
    }
    @objc func moreOptions(_ sender: NSButton) {
        let menu = NSMenu()
        func option(_ title: String, _ action: Selector) {
            menu.addItem(withTitle: title, action: action, keyEquivalent: "").target = self
        }
        option("备用作业网页", #selector(fallback))
        menu.addItem(.separator())
        option("备用 aTrust 桌面", #selector(login))
        if school != "-" { option("备用认证浏览器", #selector(legacyLogin)) }
        menu.addItem(.separator())
        option("启动网关", #selector(startGateway))
        option("停止网关…", #selector(stopGateway))
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.maxY+3), in: sender)
    }

    @objc func campusLogin() {
        guard !changing, loginPane == nil, let p = bridge, let channel = input,
              let output = responses else { return }
        if querying {
            info.stringValue = "正在完成上一项查询，结束后即可登录。"
            return
        }
        stopProgress()
        controls.forEach { $0.isEnabled = false }
        pendingPage = nil
        table?.removeFromSuperview()
        table = nil
        page?.navigationDelegate = nil
        page?.stopLoading()
        page?.removeFromSuperview()
        page = nil
        diagnostic = ""
        note.stringValue = ""
        info.stringValue = "校园 VPN  ·  登录窗口仅在本机显示"
        let writer = channel.fileHandleForWriting
        let queue = userEvents
        let send: (String) -> Void = { line in
            queue.async { try? writer.write(contentsOf: Data((line + "\n").utf8)) }
        }
        let pane = LoginPane(frame: content.bounds, automatic: school != "-", submit: send)
        loginPane = pane
        content.addSubview(pane)
        send("login")
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            do {
                while true {
                    let (packet, image) = try LoginPacket.read(output.fileHandleForReading)
                    let keepReading: Bool = DispatchQueue.main.sync {
                        guard let self = self, self.bridge === p, self.loginPane === pane else { return false }
                        if packet.auth == "end" {
                            self.finishLogin(packet.result, p, output, send)
                            return false
                        }
                        if let image = image, let number = packet.generation {
                            pane.display(image, generation: number)
                        } else if !pane.closing {
                            pane.change(packet.auth)
                        }
                        return true
                    }
                    if !keepReading { return }
                }
            } catch {
                DispatchQueue.main.async {
                    guard let self = self, self.bridge === p else { return }
                    self.disconnect()
                    self.explain("登录窗口已关闭。请检查网关和 Mac 网络，再点「重新连接」。")
                }
            }
        }
    }

    func finishLogin(_ result: String?, _ p: Process, _ output: Pipe, _ send: (String) -> Void) {
        loginPane?.removeFromSuperview()
        loginPane = nil
        controls.forEach { $0.isEnabled = true }
        connectedControls.forEach { $0.isEnabled = false }
        signInButton.isEnabled = false
        switch result {
        case "connected", "cancel": loginNotice = ""
        case "expired": loginNotice = "本次登录已超时，请重新点右上角的登录按钮。"
        case "cleanup-error": loginNotice = "临时浏览器未能正常关闭，请在 Docker 中核对状态。校园 VPN 已保留。"
        default: loginNotice = "无法显示登录窗口。请重试，或在「更多」里使用备用入口。"
        }
        explain("正在检查校园网络…")
        send("resume")
        readBridge(p, output)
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
        resumeOnWake = false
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
                    self.explain("网关已停止。下次请点「重新连接」或重新打开面板。")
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
