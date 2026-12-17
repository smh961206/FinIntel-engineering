// M1-01 仅演练本机窗口控制。fixtureHTML 由构建脚本从固定合成页生成。
import AppKit
import WebKit

final class DemoWindow: NSWindow {
    static func blocks(_ type: NSEvent.EventType) -> Bool {
        switch type {
        case .keyDown, .keyUp, .flagsChanged, .rightMouseDown, .rightMouseUp,
             .rightMouseDragged, .otherMouseDown, .otherMouseUp, .otherMouseDragged:
            return true
        default:
            return false
        }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool { true }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown && event.keyCode == 53 {
            close()
        } else if !Self.blocks(event.type) {
            super.sendEvent(event)
        }
    }
}

final class DemoPage: WKWebView {
    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation { [] }
    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool { false }
    override func menu(for event: NSEvent) -> NSMenu? { nil }
}

@main
@MainActor
final class Viewer: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private let window = DemoWindow(
        contentRect: NSRect(x: 0, y: 0, width: 650, height: 490),
        styleMask: [.titled, .closable], backing: .buffered, defer: false)
    private let page: DemoPage
    private var initial = true
    private var stopped = false
    private var pending = false
    private let owner = getppid()
    private let deadline = ContinuousClock.now + .seconds(300)

    override init() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        page = DemoPage(frame: .zero, configuration: config)
        super.init()
    }

    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        let viewer = Viewer()
        viewer.start()
        withExtendedLifetime(viewer) { app.run() }
    }

    private func start() {
        window.title = "FinIntel · 专用窗口离线演练"
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = page
        window.center()
        page.navigationDelegate = self
        page.uiDelegate = self
        page.allowsBackForwardNavigationGestures = false
        page.allowsLinkPreview = false
        page.isInspectable = false
        let policy = """
        <meta http-equiv="Content-Security-Policy" content="default-src 'none';
        script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none';
        form-action 'none'; frame-src 'none'">
        """
        page.loadHTMLString(fixtureHTML.replacingOccurrences(
            of: "<title>", with: policy + "<title>"), baseURL: nil)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(cancel), name: NSWorkspace.sessionDidResignActiveNotification,
            object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(cancel), name: NSWorkspace.willSleepNotification, object: nil)
        Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
    }

    private func stop(_ message: String, code: Int32 = 1) {
        guard !stopped else { return }
        stopped = true
        window.orderOut(nil)
        page.stopLoading()
        print(message)
        exit(code)
    }

    @objc private func cancel() { stop("窗口已关闭或失去焦点，演练终止") }
    func windowWillClose(_ notification: Notification) { cancel() }
    func windowDidResignKey(_ notification: Notification) {
        #if FOCUS_TEST
        if pending { stop("失焦后已终止演练", code: 0) }
        #endif
        cancel()
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { cancel() }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let allow = initial && action.targetFrame?.isMainFrame == true
            && action.request.url?.absoluteString == "about:blank"
        initial = false
        decisionHandler(allow ? .allow : .cancel)
        if !allow {
            #if SELF_TEST
            stop("已拒绝导航", code: pending ? 0 : 1)
            #else
            stop("已拒绝导航")
            #endif
        }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        stop("已拒绝新窗口")
        return nil
    }

    private func tick() {
        guard owner > 1, getppid() == owner else { return cancel() }
        guard ContinuousClock.now < deadline else { return stop("已超时") }
        guard !initial, !page.isLoading, !pending else { return }
        #if SELF_TEST
        precondition(window.toolbar == nil && !window.styleMask.contains(.resizable))
        precondition(!page.configuration.websiteDataStore.isPersistent && !page.isInspectable)
        precondition(DemoWindow.blocks(.keyDown) && DemoWindow.blocks(.rightMouseDown))
        precondition(!DemoWindow.blocks(.leftMouseDown))
        for key in ["l", "t", "n", "v", "c", "r"] {
            let event = NSEvent.keyEvent(with: .keyDown, location: .zero,
                modifierFlags: .command, timestamp: 0, windowNumber: window.windowNumber,
                context: nil, characters: key, charactersIgnoringModifiers: key,
                isARepeat: false, keyCode: 0)!
            precondition(window.performKeyEquivalent(with: event))
        }
        pending = true
        page.evaluateJavaScript("""
            document.getElementById('next').click();
            document.getElementById('qr').hidden && !document.body.dataset.result
            """) { value, error in
            precondition(error == nil && value as? Bool == true)
            print("窗口、快捷键、临时存储和合成页检查通过")
            #if FOCUS_TEST
            self.window.orderOut(nil)
            #else
            self.page.reload()
            #endif
        }
        #else
        pending = true
        page.evaluateJavaScript("document.body.dataset.result || ''") { value, error in
            self.pending = false
            guard error == nil, let result = value as? String,
                  self.window.isKeyWindow, ContinuousClock.now < self.deadline else {
                return self.cancel()
            }
            if result == "finished" { self.stop("演练结束，未授权", code: 0) }
            if !result.isEmpty { self.cancel() }
        }
        #endif
    }
}
