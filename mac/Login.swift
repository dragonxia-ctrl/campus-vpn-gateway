import AppKit
import Foundation

// Binary frames follow a small JSON header on the bridge's private stdout.
// Consume exactly one packet so the same pipe can return to queue mode.
struct LoginPacket: Decodable {
    let auth: String
    let result: String?
    let w: Int?
    let h: Int?
    let generation: Int?

    static func read(_ handle: FileHandle) throws -> (LoginPacket, CGImage?) {
        var header = Data()
        while header.count < 512 {
            guard let byte = try handle.read(upToCount: 1)?.first else { throw CocoaError(.fileReadCorruptFile) }
            if byte == 10 { break }
            header.append(byte)
        }
        let packet = try JSONDecoder().decode(LoginPacket.self, from: header)
        if packet.auth != "frame" { return (packet, nil) }
        guard let w = packet.w, let h = packet.h, let epoch = packet.generation, epoch > 0,
              (1...4096).contains(w), (1...2560).contains(h), w*h <= 6_000_000 else {
            throw CocoaError(.fileReadCorruptFile)
        }
        var bytes = Data()
        let length = w*h*4
        bytes.reserveCapacity(length)
        while bytes.count < length {
            guard let data = try handle.read(upToCount: length - bytes.count), !data.isEmpty else {
                throw CocoaError(.fileReadCorruptFile)
            }
            bytes.append(data)
        }
        let format = CGBitmapInfo.byteOrder32Little.union(
            CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipFirst.rawValue))
        guard let source = CGDataProvider(data: bytes as CFData),
              let image = CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 32,
                                  bytesPerRow: w*4, space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: format, provider: source, decode: nil,
                                  shouldInterpolate: true, intent: .defaultIntent) else {
            throw CocoaError(.fileReadCorruptFile)
        }
        return (packet, image)
    }

    static func location(_ point: CGPoint, in size: CGSize, pixels: CGSize) -> (Int, Int)? {
        guard pixels.width > 0, pixels.height > 0, size.width > 0, size.height > 0 else { return nil }
        let scale = min(size.width/pixels.width, size.height/pixels.height)
        let x = (point.x - (size.width - pixels.width*scale)/2)/scale
        let y = (point.y - (size.height - pixels.height*scale)/2)/scale
        guard x >= 0, y >= 0, x < pixels.width, y < pixels.height else { return nil }
        return (Int(x), Int(y))
    }
}

@MainActor
final class CampusScreen: NSView {
    var submit: ((String) -> Void)?
    var generation = 0
    var frameImage: CGImage? {
        didSet { needsDisplay = true }
    }
    var lastPoint: (Int, Int)?
    override var acceptsFirstResponder: Bool { true }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.windowBackgroundColor.setFill()
        bounds.fill()
        guard let image = frameImage, let context = NSGraphicsContext.current?.cgContext else { return }
        let scale = min(bounds.width/CGFloat(image.width), bounds.height/CGFloat(image.height))
        let width = CGFloat(image.width)*scale
        let height = CGFloat(image.height)*scale
        context.interpolationQuality = .high
        context.draw(image, in: CGRect(x: (bounds.width-width)/2, y: (bounds.height-height)/2,
                                       width: width, height: height))
    }

    func pointer(_ event: NSEvent, _ mask: Int) {
        guard let image = frameImage else { return }
        let p = convert(event.locationInWindow, from: nil)
        let point = LoginPacket.location(CGPoint(x: p.x, y: bounds.height-p.y), in: bounds.size,
                                         pixels: CGSize(width: image.width, height: image.height))
        guard let (x,y) = point ?? (mask == 0 ? lastPoint : nil) else { return }
        lastPoint = mask == 0 ? nil : (x,y)
        submit?("p \(generation) \(mask) \(x) \(y)")
    }

    override func mouseDown(with event: NSEvent) {
        window?.makeFirstResponder(self)
        pointer(event, 1)
    }
    override func mouseDragged(with event: NSEvent) { pointer(event, 1) }
    override func mouseUp(with event: NSEvent) { pointer(event, 0) }
    override func scrollWheel(with event: NSEvent) {
        if event.scrollingDeltaY != 0 {
            pointer(event, event.scrollingDeltaY > 0 ? 8 : 16)
            pointer(event, 0)
        }
    }
    override func keyDown(with event: NSEvent) {
        guard frameImage != nil, !event.modifierFlags.contains(.command),
              !event.modifierFlags.contains(.control) else { return }
        let special: [UInt16: Int] = [36: 0xff0d, 76: 0xff0d, 48: 0xff09, 51: 0xff08,
            53: 0xff1b, 117: 0xffff, 123: 0xff51, 124: 0xff53, 125: 0xff54, 126: 0xff52]
        if let key = special[event.keyCode] {
            submit?("k \(generation) \(key)")
        } else if let code = event.characters?.first?.asciiValue, (32...126).contains(code) {
            submit?("k \(generation) \(code)")
        }
    }
}

@MainActor
final class LoginPane: NSView {
    let screen = CampusScreen()
    let title = NSTextField(labelWithString: "Opening aTrust…")
    let hint = NSTextField(labelWithString: "Connecting to the local desktop.")
    let spinner = NSProgressIndicator()
    let back = NSButton(title: "Back to aTrust", target: nil, action: nil)
    let finish = NSButton(title: "Return to Panel", target: nil, action: nil)
    let automatic: Bool
    var stage = "starting"
    var closing = false
    var browserOpen = false

    init(frame: NSRect, automatic: Bool, submit: @escaping (String) -> Void) {
        self.automatic = automatic
        super.init(frame: frame)
        self.autoresizingMask = [.width, .height]
        screen.submit = submit
        title.font = .systemFont(ofSize: 17, weight: .semibold)
        hint.font = .systemFont(ofSize: 13)
        hint.textColor = .secondaryLabelColor
        hint.lineBreakMode = .byTruncatingTail
        let text = NSStackView(views: [title, hint])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 4
        let icon = NSImageView(image: NSImage(systemSymbolName: "lock.shield.fill",
                                               accessibilityDescription: "Campus sign-in") ?? NSImage())
        icon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 26, weight: .medium)
        icon.contentTintColor = .controlAccentColor
        let space = NSView()
        space.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let bar = NSStackView(views: [icon, text, space, back, finish])
        bar.spacing = 14
        back.target = self
        back.action = #selector(switchPage)
        finish.target = self
        finish.action = #selector(done)
        spinner.style = .spinning
        spinner.isDisplayedWhenStopped = false
        spinner.startAnimation(nil)
        for element in [bar, screen, spinner] {
            element.translatesAutoresizingMaskIntoConstraints = false
            addSubview(element)
        }
        NSLayoutConstraint.activate([
            bar.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 22),
            bar.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -20),
            bar.topAnchor.constraint(equalTo: topAnchor, constant: 10),
            screen.topAnchor.constraint(equalTo: bar.bottomAnchor, constant: 12),
            screen.bottomAnchor.constraint(equalTo: bottomAnchor),
            screen.leadingAnchor.constraint(equalTo: leadingAnchor),
            screen.trailingAnchor.constraint(equalTo: trailingAnchor),
            spinner.centerXAnchor.constraint(equalTo: screen.centerXAnchor),
            spinner.centerYAnchor.constraint(equalTo: screen.centerYAnchor)
        ])
        change("starting")
    }

    required init?(coder: NSCoder) { fatalError() }

    @objc func switchPage() {
        if closing { return }
        back.isEnabled = false
        screen.submit?(stage == "browser" ? "client" : "browser")
    }

    @objc func done() {
        if closing { return }
        closing = true
        change("closing")
        screen.submit?("cancel")
    }

    func change(_ step: String) {
        stage = step
        if step == "browser" { browserOpen = true }
        if step == "building" || step == "fresh" { browserOpen = false }
        screen.frameImage = nil
        screen.lastPoint = nil
        spinner.startAnimation(nil)
        back.isHidden = !automatic || !["browser", "client", "fresh"].contains(step)
        back.isEnabled = true
        back.title = step == "browser" ? "Back to aTrust" : "Open Browser"
        finish.title = browserOpen || step == "building" ? "Cancel Sign-In" : "Return to Panel"
        finish.isEnabled = !closing
        switch step {
        case "client" where browserOpen:
            title.stringValue = "Waiting for the campus route"
            hint.stringValue = "The sign-in browser is still open. Click Open Browser to return to it."
        case "client", "fresh":
            title.stringValue = "Campus VPN · aTrust"
            hint.stringValue = step == "fresh" ? "In aTrust, close the expired prompt and click Log In again." :
                (automatic ? "Check campus access. If prompted, click Log In to open the school page." : "Check campus access in aTrust.")
        case "building":
            title.stringValue = "Preparing the sign-in browser"
            hint.stringValue = "The first launch may take several minutes."
        case "browser":
            title.stringValue = "School sign-in"
            hint.stringValue = "After verification, leave this open. The panel returns when aTrust connects."
        case "closing":
            title.stringValue = "Returning to the panel…"
            hint.stringValue = "The campus VPN stays running."
        default:
            title.stringValue = "Opening the local desktop…"
            hint.stringValue = "Waiting for the gateway display."
        }
    }

    func display(_ image: CGImage, generation: Int) {
        guard !closing else { return }
        let first = screen.frameImage == nil
        screen.generation = generation
        screen.frameImage = image
        spinner.stopAnimation(nil)
        if first { window?.makeFirstResponder(screen) }
    }
}
