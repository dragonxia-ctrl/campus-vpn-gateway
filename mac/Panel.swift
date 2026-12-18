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
    let tunnel: String?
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

enum PanelAppearance: String, CaseIterable {
    case system = "System", light = "Light", dark = "Dark"

    static let key = "PanelAppearance"
    var appearance: NSAppearance? {
        switch self {
        case .system: return nil
        case .light: return NSAppearance(named: .aqua)
        case .dark: return NSAppearance(named: .darkAqua)
        }
    }
}

// Resolve the semantic background on every appearance change. A CGColor
// assigned once to the layer would keep its original light or dark value.
final class PanelSurface: NSView {
    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        // AppKit can invalidate a region larger than this view, including the toolbar.
        NSColor.textBackgroundColor.setFill()
        dirtyRect.intersection(bounds).fill()
    }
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
    var routeCheck: DispatchWorkItem?
    var routeAttempts = 0
    lazy var recoveryButton = button("Restart Gateway…", "arrow.triangle.2.circlepath",
                                     #selector(recoverGateway))
    var loginPane: LoginPane?
    var controls: [NSButton] = []
    var connectedControls: [NSButton] = []
    var signInButton: NSButton!
    var loginNotice = ""
    let userEvents = DispatchQueue(label: "campus.display.input")
    let school = Bundle.main.object(forInfoDictionaryKey: "CVGSchool") as? String ?? "-"
    let tuna = Bundle.main.object(forInfoDictionaryKey: "CVGTuna") as? Bool ?? false
    let info = NSTextField(labelWithString: "Checking the gateway…")
    let content = PanelSurface()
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

    func appearancePicker() -> NSSegmentedControl {
        let modes = PanelAppearance.allCases
        let saved = UserDefaults.standard.string(forKey: PanelAppearance.key) ?? ""
        let mode = PanelAppearance(rawValue: saved) ?? .system
        NSApp.appearance = mode.appearance
        let picker = NSSegmentedControl(labels: modes.map(\.rawValue), trackingMode: .selectOne,
                                        target: self, action: #selector(changeAppearance(_:)))
        picker.selectedSegment = modes.firstIndex(of: mode)!
        picker.setAccessibilityLabel("Panel appearance")
        picker.setToolTip("Follow the Mac appearance", forSegment: 0)
        picker.setToolTip("Use light mode", forSegment: 1)
        picker.setToolTip("Use dark mode", forSegment: 2)
        return picker
    }

    @objc func changeAppearance(_ picker: NSSegmentedControl) {
        guard PanelAppearance.allCases.indices.contains(picker.selectedSegment) else { return }
        let mode = PanelAppearance.allCases[picker.selectedSegment]
        UserDefaults.standard.set(mode.rawValue, forKey: PanelAppearance.key)
        NSApp.appearance = mode.appearance
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let appearance = appearancePicker()
        let bar = NSMenu()
        let app = NSMenuItem()
        bar.addItem(app)
        let menu = NSMenu()
        menu.addItem(withTitle: "Quit Campus Panel", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        app.submenu = menu
        let edit = NSMenuItem()
        bar.addItem(edit)
        let actions = NSMenu(title: "Edit")
        for (name, selector, key) in [("Copy", "copy:", "c"), ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")] {
            actions.addItem(withTitle: name, action: NSSelectorFromString(selector), keyEquivalent: key)
        }
        edit.submenu = actions
        NSApp.mainMenu = bar
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1150, height: 780),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Campus Panel"
        window.minSize = NSSize(width: 1000, height: 500)
        window.isReleasedWhenClosed = false
        let refresh = button("Jobs Website", "globe", #selector(reloadPage))
        let jobs = button("My Queue", "list.bullet.rectangle", #selector(myQueue))
        (queueFirst ? jobs : refresh).keyEquivalent = "r"
        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let retry = button("Reconnect", "arrow.clockwise", #selector(reconnect))
        let more = button("More", "ellipsis.circle", #selector(moreOptions(_:)))
        signInButton = button("School Sign In", "lock.shield.fill", #selector(campusLogin))
        signInButton.bezelColor = .controlAccentColor
        signInButton.isEnabled = false
        controls = [jobs, refresh, retry, signInButton, more]
        connectedControls = [jobs, refresh]
        let header = NSStackView(views: [jobs, refresh, retry, spacer, appearance, signInButton, more])
        header.spacing = 10
        let footer = NSTextField(labelWithString: "Closing this window keeps the VPN running.")
        footer.textColor = .secondaryLabelColor
        info.font = .monospacedSystemFont(ofSize: 12, weight: .medium)
        info.lineBreakMode = .byTruncatingTail
        let bottom = NSStackView(views: [info, NSView(), footer])
        let view = window.contentView!
        content.clipsToBounds = true
        for v in [header, content, bottom] {
            v.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(v)
        }
        note.alignment = .center
        note.font = .systemFont(ofSize: 17, weight: .medium)
        note.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(note)
        recoveryButton.isHidden = true
        recoveryButton.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(recoveryButton)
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
            note.widthAnchor.constraint(equalToConstant: 620),
            recoveryButton.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            recoveryButton.topAnchor.constraint(equalTo: note.bottomAnchor, constant: 20)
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
        explain("Panel paused for sleep. The network will be checked after wake.")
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
        cancelRouteCheck()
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
        signInButton.title = school == "-" ? "Open aTrust" : "School Sign In"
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
            "Waiting for the network and outer VPN to stabilize…\nConnect the system VPN in System Settings. The panel will resume automatically." :
            "Checking the Mac network and campus VPN route…")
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
                case 3: self.explain("Cannot verify the Mac network.\nCheck your network and outer VPN. Reconnect when the connection is stable.")
                case 4, 5: self.explain("The campus route changed. Click Reconnect to check again.")
                case 6: self.explain("Cannot verify the gateway. Check Docker Desktop and click Reconnect.")
                case 8: self.explain("Canceled. Saved network profiles are unchanged.")
                case 9 where self.outerVPN: self.reconnect()
                default: self.explain("Connection ended. Check Docker Desktop and your gateway settings.")
                }
            }
        }
        do {
            try p.run()
            readBridge(p, output)
        } catch {
            disconnect()
            explain("Could not start the local gateway helper.")
        }
    }

    func cancelRouteCheck() {
        routeCheck?.cancel()
        routeCheck = nil
        routeAttempts = 0
        recoveryButton.isHidden = true
    }

    @objc func recoverGateway() {
        guard let p = bridge, !querying, !changing, !recoveryButton.isHidden,
              loginPane == nil, page == nil else { return }
        routeCheck?.cancel()
        let dialog = NSAlert()
        dialog.messageText = "Restart the campus gateway?"
        dialog.informativeText = "This can close campus connections and require a new school sign-in. Your Mac VPN and submitted jobs will stay running."
        dialog.addButton(withTitle: "Cancel")
        dialog.addButton(withTitle: "Restart Gateway")
        let decision = dialog.runModal()
        guard bridge === p, !querying, !changing, loginPane == nil, page == nil else { return }
        cancelRouteCheck()
        if decision == .alertSecondButtonReturn {
            explain("Rechecking the tunnel before restarting the campus gateway…")
            request("recover")
        } else {
            request("route")
        }
    }

    func waitForRoute(_ p: Process, tunnel: String?) {
        signInButton.title = "Open aTrust"
        recoveryButton.isHidden = tunnel != "inactive" || routeAttempts < 4
        recoveryButton.isEnabled = true
        switch tunnel {
        case "inactive":
            explain("Campus tunnel inactive\naTrust has lost its campus routes. Click Open aTrust and sign in if prompted. Leave the browser open until the panel returns." +
                    (recoveryButton.isHidden ? "" : "\nIf aTrust still shows Connected, you can restart the gateway."))
        case "partial":
            explain("Cluster route missing\naTrust has campus routes, but none provides an active connection to this cluster. Check cluster access with your school. The panel will keep checking.")
        case "recent":
            explain("Waiting for aTrust to connect\nA sign-in request was issued recently. Click Open aTrust to check its status. Leave the sign-in browser open until the panel returns.")
        case "starting":
            explain("Waiting for the campus tunnel to start…\nThe panel will check again automatically.")
        default:
            explain("Waiting for the campus route\nClick Open aTrust and sign in if prompted. Leave the browser open until the panel returns.")
        }
        routeAttempts += 1
        let task = DispatchWorkItem { [weak self] in
            guard let self, self.bridge === p, self.loginPane == nil, !self.querying,
                  !self.changing, self.page == nil else { return }
            self.request("route")
        }
        routeCheck = task
        DispatchQueue.main.asyncAfter(deadline: .now() + (routeAttempts <= 4 ? 5 : 20), execute: task)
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
                    self.explain("Network and outer VPN verified. Checking the campus gateway…")
                    try? self.input?.fileHandleForWriting.write(contentsOf: Data("CHECK\n".utf8))
                    self.readBridge(p, output)
                    return
                }
                if let session = session {
                    self.querying = false
                    self.cancelRouteCheck()
                    self.show(session)
                    return
                }
                if let offline = offline {
                    self.querying = false
                    self.signInButton.isEnabled = true
                    if offline.offline == "route-pending" {
                        self.waitForRoute(p, tunnel: offline.tunnel)
                    } else if offline.offline == "stopped" {
                        self.cancelRouteCheck()
                        self.signInButton.title = "Start and Sign In"
                        self.explain("Campus gateway stopped\nClick Start and Sign In to open aTrust.")
                    } else {
                        self.disconnect()
                        self.explain("Unknown gateway status. Click Reconnect.")
                        return
                    }
                    if !self.loginNotice.isEmpty { self.explain(self.loginNotice) }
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
                let names = ["inet": "IPv4 routes", "inet6": "IPv6 routes", "dns": "DNS",
                             "proxy": "system proxy", "vpn": "outer VPN service or server",
                             "uplink": "physical network or gateway"]
                let fields = review.changes.compactMap { names[$0] }.joined(separator: ", ")
                let dialog = NSAlert()
                let canSave = self.outerVPN && review.canSave == true
                let unidentified = review.changes.contains("unidentified")
                dialog.messageText = unidentified ? "Could not identify the network gateway" :
                    (review.first == true ? "Remember this network and outer VPN?" :
                        (review.changes.contains("uplink") ? "New physical network detected" : "Network changed"))
                let reference = review.first == true ? "the original baseline" : "a saved profile"
                var difference = unidentified ? "The gateway could not be verified. This network cannot be saved. " : ""
                if !fields.isEmpty {
                    difference += "Compared with " + (self.outerVPN ? reference : "the original baseline") +
                        ", these settings changed: " + fields + "."
                } else if !unidentified {
                    difference = "Routes, DNS and proxy match the original baseline."
                }
                dialog.informativeText = difference + "\nCheck your current network, VPN and internet connection. Cancel if the change is unexpected.\n" +
                    (canSave ? "Remember this combination to resume after address changes. Only fingerprints are saved locally." :
                     "Use this network for this session only. The saved baseline stays unchanged.")
                dialog.addButton(withTitle: "Cancel")
                if canSave { dialog.addButton(withTitle: "Remember and Continue") }
                dialog.addButton(withTitle: "Use Once")
                self.reviewAlert = dialog
                dialog.beginSheetModal(for: self.window) { [weak self] answer in
                    guard let self = self, self.bridge === p else { return }
                    self.reviewAlert = nil
                    let remember = canSave && answer == .alertSecondButtonReturn
                    let once = answer == (canSave ? .alertThirdButtonReturn : .alertSecondButtonReturn)
                    guard remember || once else {
                        self.disconnect()
                        self.explain("Canceled. Saved network profiles are unchanged.")
                        return
                    }
                    self.temporary = once
                    self.explain("Checking campus gateway and route…")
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
            explain("Invalid connection settings. Connection stopped.")
            return
        }
        host = session.host
        connectedControls.forEach { $0.isEnabled = true }
        signInButton.isEnabled = true
        signInButton.title = school == "-" ? "Open aTrust" : "School Sign In"
        let config = WKWebViewConfiguration()
        let data = WKWebsiteDataStore.nonPersistent()
        var proxy = ProxyConfiguration(httpCONNECTProxy: .hostPort(host: "127.0.0.1", port: port))
        proxy.allowFailover = false
        proxy.applyCredential(username: "panel", password: session.secret)
        data.proxyConfigurations = [proxy]
        config.websiteDataStore = data
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let v = WKWebView(frame: content.bounds, configuration: config)
        v.underPageBackgroundColor = .textBackgroundColor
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
        info.stringValue = "Gateway ready in \(session.ready_ms) ms. Loading the jobs website…"
    }

    func request(_ action: String) {
        guard !querying, let p = bridge, let output = responses, let channel = input else { return }
        querying = true
        recoveryButton.isEnabled = false
        signInButton.isEnabled = false
        do {
            try channel.fileHandleForWriting.write(contentsOf: Data((action + "\n").utf8))
            readBridge(p, output)
        } catch {
            querying = false
            signInButton.isEnabled = true
            stopProgress()
            explain("Connection closed. Click Reconnect.")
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
                checkWeb("The jobs website did not respond in time.")
            } else {
                explain("Waiting for the jobs website…  \(seconds) s\nThe panel will check HTTPS after 15 seconds.")
            }
            return
        }
        let seconds = Int(-queryStart.timeIntervalSinceNow)
        explain("Checking your Slurm queue…  \(seconds) s\nThe panel retries once if the connection to the SSH port times out.")
    }

    func stopProgress() {
        progress?.invalidate()
        progress = nil
    }

    func queueFailed(_ code: String) {
        queuePortTimeout = code == "tcp-timeout"
        let hints = [
            "tcp-timeout": "Two attempts to reach port 22 timed out before SSH authentication.\nCheck aTrust and the cluster login service.",
            "ssh-timeout": "The SSH server did not respond in time. Try again shortly.",
            "ssh-handshake-timeout": "The SSH handshake timed out. Try again shortly.",
            "ssh-auth-timeout": "SSH authentication timed out. Check your key and Keychain prompts.",
            "ssh-channel-timeout": "Signed in, but the server did not open a command channel in time.",
            "slurm-timeout": "Slurm did not respond in time. Click My Queue to refresh.",
            "ssh-refused": "The SSH port refused the connection. Check the cluster login service.",
            "ssh-unreachable": "The gateway cannot reach the cluster. Check the campus route.",
            "ssh-reset": "The SSH connection was reset. Click My Queue to retry.",
            "ssh-closed": "The SSH connection closed early. Check aTrust and the login service.",
            "host-key": "The cluster host key could not be verified. Check with the administrator before changing any keys.",
            "auth": "SSH authentication failed. Check the selected account and unlock the configured key.",
            "agent": "The local SSH agent could not sign. Check whether the key is unlocked.",
            "ssh-local": "Could not run the local SSH client.",
            "ssh-connect": "No SSH response. Check aTrust and cluster connectivity.",
            "slurm": "The cluster could not return the queue. Check Slurm availability and permissions."
        ]
        let message = hints[code] ?? "SSH did not finish. Check the campus VPN and cluster."
        let seconds = String(format: "%.1f", -queryStart.timeIntervalSinceNow)
        explain("Queue unavailable (\(code)) · \(seconds) s\n" + message)
    }

    func displayJobs(_ rows: [Job], retried: Bool) {
        let scroll = NSTextView.scrollableTextView()
        scroll.backgroundColor = .textBackgroundColor
        scroll.frame = content.bounds
        scroll.autoresizingMask = [.width, .height]
        guard let text = scroll.documentView as? NSTextView else { return }
        text.isEditable = false
        text.backgroundColor = .textBackgroundColor
        text.isSelectable = true
        text.textContainerInset = NSSize(width: 46, height: 36)
        text.font = .monospacedSystemFont(ofSize: 16, weight: .regular)
        text.textColor = .labelColor
        func cell(_ field: String, _ width: Int) -> String {
            let safe = String(field.filter { $0.isASCII && !$0.isNewline && !$0.isWhitespace })
            return safe + String(repeating: " ", count: max(2, width - safe.count))
        }
        let time = DateFormatter.localizedString(from: Date(), dateStyle: .none, timeStyle: .medium)
        var body = "My Slurm Queue     ·     \(time)     ·     Click My Queue to refresh\n\n"
        if rows.isEmpty {
            body += "No pending or running jobs.\nCompleted jobs are excluded."
        } else {
            body += "Job ID                    State                    Elapsed\n"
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
        let connection = retried ? "SSH verified after retry" : "SSH verified"
        info.stringValue = "\(connection)  ·  \(seconds) s  ·  \(rows.count) jobs shown (up to 100)"
    }

    @objc func reloadPage() {
        if querying || loginPane != nil { return }
        table?.removeFromSuperview()
        table = nil
        diagnostic = ""
        if queuePortTimeout, page != nil {
            checkWeb("The previous connection to port 22 timed out.", beforeLoad: true)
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
        explain(reason + "\nChecking port 443 and the TLS certificate. This takes up to 15 seconds and sends no login data.")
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
            "certificate-18": "Self-signed certificate",
            "certificate-19": "Untrusted self-signed certificate in the chain",
            "certificate-20": "Missing issuer or intermediate certificate",
            "certificate-21": "Certificate chain could not be verified",
            "certificate-64": "Certificate does not cover this IP address",
            "certificate-10": "Certificate expired",
            "certificate-9": "Certificate not yet valid",
            "tcp-timeout": "Port 443 timed out",
            "tcp-refused": "Port 443 refused the connection",
            "tcp-unreachable": "Web server unreachable",
            "check-timeout": "HTTPS check timed out after 15 seconds",
            "stream-closed": "The relay closed early",
            "protocol": "TLS handshake incomplete",
            "verified": "TLS verified, but the page failed to load"
        ]
        let hint: String
        if code.hasPrefix("certificate-") {
            hint = "Port 443 responded. Ask the administrator to verify the certificate and address."
        } else if code == "tcp-timeout" && beforeLoad {
            hint = "Both ports timed out. Check the campus VPN and cluster availability."
        } else {
            hint = "Check the campus VPN and web service. My Queue uses SSH independently."
        }
        diagnostic += " · " + (reasons[code] ?? "Could not verify the connection") + " (\(code))"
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
            explain("The jobs website could not start loading. Click Reconnect.")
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
            info.stringValue = "Blocked a different website or new window. See More for the fallback browser."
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
        first = "First display in \(Int(-opening.timeIntervalSinceNow * 1000)) ms    "
        info.stringValue = first + "Loading content…"
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView === page, !webView.isHidden else { return }
        info.stringValue = first + "Page loaded in \(Int(-opening.timeIntervalSinceNow * 1000)) ms    ·    " +
            (temporary ? "One-time network" : (outerVPN ? "Remembered network" : "Saved baseline"))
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
            if webView.isHidden { explain("Loading canceled or redirect blocked. Check the sign-in method.") }
            return
        }
        page?.isHidden = true
        if (-1206 ... -1200).contains(code) {
            checkWeb("Secure connection failed (\(code))")
        } else if [NSURLErrorTimedOut, NSURLErrorCannotConnectToHost, NSURLErrorNetworkConnectionLost].contains(code) {
            checkWeb("Website connection failed (\(code))")
        } else {
            explain("Page unavailable (\(code)).\nCheck the campus VPN or choose More > Open Jobs in Firefox.")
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
        option("Open Jobs in Firefox", #selector(fallback))
        menu.addItem(.separator())
        option("Open aTrust in Screen Sharing", #selector(login))
        if school != "-" { option("Open Sign-In Browser", #selector(legacyLogin)) }
        menu.addItem(.separator())
        option("Start Gateway", #selector(startGateway))
        option("Stop Gateway…", #selector(stopGateway))
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.maxY+3), in: sender)
    }

    @objc func campusLogin() {
        guard !changing, loginPane == nil, let p = bridge, let channel = input,
              let output = responses else { return }
        if querying {
            info.stringValue = "Finishing the previous query. Try again in a moment."
            return
        }
        cancelRouteCheck()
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
        info.stringValue = "Campus VPN  ·  The sign-in screen stays on this Mac."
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
                    self.explain("The sign-in window closed. Check your network and click Reconnect.")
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
        case "expired": loginNotice = "Sign-in timed out. Open aTrust to try again."
        case "cleanup-error": loginNotice = "Could not close the temporary browser. Check Docker. The gateway is still running."
        default: loginNotice = "Could not display sign-in. Try again or choose a fallback under More."
        }
        explain("Checking the campus route…")
        send("resume")
        readBridge(p, output)
    }
    @objc func startGateway() { openPanel(start: true) }
    @objc func stopGateway() {
        if changing { return }
        let a = NSAlert()
        a.messageText = "Stop the campus VPN gateway?"
        a.informativeText = "This disconnects SSH and web sessions. To keep the VPN running, cancel and close the window instead."
        a.addButton(withTitle: "Cancel")
        a.addButton(withTitle: "Stop Gateway")
        if a.runModal() == .alertSecondButtonReturn { stopConfirmed() }
    }

    func stopConfirmed() {
        if changing { return }
        resumeOnWake = false
        changing = true
        disconnect()
        explain("Stopping the gateway gracefully…")
        let p = command("cvg", ["stop", "--confirm"])
        p.terminationHandler = { [weak self] child in
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.changing = false
                if child.terminationStatus != 0 {
                    self.explain("Could not stop the gateway. Check Docker and the gateway status.")
                } else {
                    self.explain("Gateway stopped. Click Reconnect to check the gateway again.")
                }
            }
        }
        do { try p.run() } catch {
            changing = false
            explain("Could not run the gateway command.")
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
