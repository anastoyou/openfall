import SwiftUI
import WebKit

struct SavedFile: Identifiable {
    let url: URL
    var id: URL { url }
}

/// The page of the computer, and what it can ask of this app. The page calls the app
/// OpenFallApp and hears back through its function fromApp. See openfall/web/assistant.js.
@MainActor
final class Page: NSObject, ObservableObject {
    /// Set by Siri or Shortcuts: listen as soon as the page is ready.
    static var listenAtStart = false

    @Published var message: String?
    @Published var canScan = false
    @Published var canRetry = false
    @Published var isScanning = false
    @Published var saved: SavedFile?

    let web: WKWebView
    private let ear = Ear()
    private var address = ""
    private var link = ""
    private var isReady = false
    private var isLost = false  // No answer for so long that scanning is offered, too
    private var wasAway = false
    private var round = 0  // Counts the loads, so that only the newest one goes on
    private var patience: Task<Void, Never>?
    private var destinations: [ObjectIdentifier: URL] = [:]
    private static let lostSeconds = 60  // As in web/phone.js

    override init() {
        let settings = WKWebViewConfiguration()
        settings.allowsInlineMediaPlayback = true
        settings.mediaTypesRequiringUserActionForPlayback = []
        settings.applicationNameForUserAgent = "OpenFallPhone/1.2"
        web = WKWebView(frame: .zero, configuration: settings)
        super.init()
        web.configuration.userContentController.addUserScript(WKUserScript(
            source: Page.script(), injectionTime: .atDocumentStart, forMainFrameOnly: true))
        web.configuration.userContentController.add(Receiver(page: self), name: "openfall")
        web.navigationDelegate = self
        web.uiDelegate = self
        web.isOpaque = false
        web.allowsLinkPreview = false
        web.scrollView.bounces = false
        ear.tell = { [weak self] in self?.tell($0) }
        open()
    }

    /// A page asks for some answers at once, but messages to an app have none. So these are
    /// written into the page before it starts.
    private static func script() -> String {
        let about: [String: Any] = [
            "popup": false, "can_control": false, "speech": Ear.works,
            "language": Locale.preferredLanguages.first ?? "en-US",
            "help": "Say “Hey Siri, ask OpenFall”, or put “Talk to OpenFall” on the Action Button or the "
                + "Home Screen with the Shortcuts app. Apple allows no app to control other apps on an iPhone, "
                + "so tasks work on your computer.",
        ]
        let data = (try? JSONSerialization.data(withJSONObject: about)) ?? Data("{}".utf8)
        return """
        (() => {
          const send = (name, ...values) => webkit.messageHandlers.openfall.postMessage({name, values});
          const about = JSON.stringify(\(String(decoding: data, as: UTF8.self)));
          window.OpenFallApp = {about: () => about, apps: () => '[]'};
          for (const name of ['listen', 'finish', 'remember', 'act', 'show', 'open', 'close', 'ask', 'set', 'hide'])
            window.OpenFallApp[name] = (...values) => send(name, ...values);
        })();
        """
    }

    // Connection

    func scanned(_ text: String) {
        guard Page.isLink(text) else {
            message = "That is not an OpenFall QR code. On your computer, open OpenFall and choose Phone & remote."
            canScan = true
            canRetry = Pairing.load() != nil
            return
        }
        begin(text)
    }

    func open() {
        guard let pairing = Pairing.load() else {
            message = "On your computer, open OpenFall, choose Phone & remote, then scan the QR code."
            canScan = true
            canRetry = false
            return
        }
        begin(pairing.address + "/")
    }

    func left() {
        wasAway = true
    }

    func returned() {
        if isLost && wasAway && !isScanning {
            open()
        }
        wasAway = false
        listenIfAsked()
    }

    /// This phone is paired, so at first it only waits. Scanning is offered much later.
    private func begin(_ link: String) {
        isLost = false
        message = "Connecting to your computer…"
        canScan = false
        canRetry = false
        patience?.cancel()
        patience = Task { [weak self] in
            try? await Task.sleep(for: .seconds(Page.lostSeconds))
            guard !Task.isCancelled else { return }
            self?.offerScan()
        }
        load(link)
    }

    private func offerScan() {
        guard !isReady else { return }
        isLost = true
        message = "Your computer did not answer. Check that it is on and OpenFall is running. This app goes on "
            + "trying. After a restart it can take ten minutes until it finds the computer, or scan the new QR code."
        canScan = true
        canRetry = true
    }

    /// From the QR code, or from the page, which adds what the user chose, such as &speak=yes
    private static func isLink(_ text: String) -> Bool {
        text.range(of: #"^https://[a-z0-9-]+\.(?:trycloudflare\.com|[a-z0-9-]+\.ts\.net)/#[A-Za-z0-9_-]{20,100}"#
                       + #"(?:&[a-z]{1,20}=[A-Za-z0-9_-]{1,20}){0,9}$"#,
                   options: .regularExpression) != nil
    }

    private static func origin(_ url: URL?) -> String {
        guard let url, let host = url.host, url.port == nil else { return "" }
        return "\(url.scheme ?? "")://\(host)"
    }

    private func load(_ link: String) {
        guard let url = URL(string: link) else { return }
        self.link = link
        address = Page.origin(url)
        isReady = false
        round += 1
        web.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15))
    }

    /// The computer is not there. It may have restarted, so look for its new address.
    private func failed() {
        guard !isReady else { return }
        let failedRound = round
        Task {
            let pairing = Pairing.load()
            if let pairing, !pairing.token.isEmpty, let link = await Computer.newLink(pairing) {
                if failedRound == round { load(link) }
                return
            }
            try? await Task.sleep(for: .seconds(isLost ? 10 : 3))
            guard failedRound == round, !isReady else { return }
            if isLost, let pairing {
                load(pairing.address + "/")  // A code that was scanned has ended
            } else {
                load(link)
            }
        }
    }

    // The page

    func tell(_ event: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: event) else { return }
        web.evaluateJavaScript("window.fromApp?.(\(String(decoding: data, as: UTF8.self)))")
    }

    func listenIfAsked() {
        guard isReady, Page.listenAtStart else { return }
        Page.listenAtStart = false
        tell(["type": "wake"])
    }

    fileprivate func heard(_ name: String, _ values: [Any]) {
        switch name {
        case "listen": ear.start(language: values.first as? String ?? "")
        case "finish": ear.finish()
        case "remember": remember(values)
        default: break  // The rest is for Android
        }
    }

    private func remember(_ values: [Any]) {
        guard let token = values.first as? String, !token.isEmpty else {
            Pairing.forget()
            return
        }
        var pairing = Pairing(address: address, token: token)
        if let text = values.dropFirst().first as? String,
           let find = try? JSONDecoder().decode([String: String].self, from: Data(text.utf8)) {
            pairing.topic = find["topic"] ?? ""
            pairing.key = find["key"] ?? ""
        }
        pairing.save()
    }
}

/// The web view keeps its receiver, so this keeps the page only loosely.
private final class Receiver: NSObject, WKScriptMessageHandler {
    weak var page: Page?

    init(page: Page) {
        self.page = page
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, let body = message.body as? [String: Any],
              let name = body["name"] as? String else { return }
        page?.heard(name, body["values"] as? [Any] ?? [])
    }
}

extension Page: WKNavigationDelegate {
    func webView(_ web: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if Page.origin(url) == address {
            return decisionHandler(action.shouldPerformDownload ? .download : .allow)
        }
        decisionHandler(.cancel)
        if url.scheme == "openfall" {
            isScanning = true
        } else if Page.isLink(url.absoluteString), action.targetFrame?.isMainFrame ?? true {
            begin(url.absoluteString)
        } else if url.scheme == "https", action.navigationType == .linkActivated {
            UIApplication.shared.open(url)
        }
    }

    func webView(_ web: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let status = (response.response as? HTTPURLResponse)?.statusCode ?? 200
        if response.isForMainFrame, response.response.url?.path.hasPrefix("/files/") == true, status == 200 {
            decisionHandler(.download)
        } else if response.isForMainFrame, status >= 400 {
            decisionHandler(.cancel)
            failed()
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ web: WKWebView, didFinish navigation: WKNavigation!) {
        guard Page.origin(web.url) == address else { return }
        isReady = true
        isLost = false
        patience?.cancel()
        message = nil
        listenIfAsked()
    }

    func webView(_ web: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let isOurs = (error as NSError).domain == NSURLErrorDomain && (error as NSError).code != NSURLErrorCancelled
        if isOurs { failed() }
    }

    func webViewWebContentProcessDidTerminate(_ web: WKWebView) {
        open()  // iOS closed the page to save memory
    }

    func webView(_ web: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ web: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }
}

extension Page: WKDownloadDelegate {
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appendingPathComponent(suggestedFilename)
        destinations[ObjectIdentifier(download)] = file
        completionHandler(file)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let file = destinations.removeValue(forKey: ObjectIdentifier(download)) {
            saved = SavedFile(url: file)
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        destinations.removeValue(forKey: ObjectIdentifier(download))
        tell(["type": "notice", "text": "The file could not be saved. Try again."])
    }
}

extension Page: WKUIDelegate {
    func webView(_ web: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        let isOurs = "\(origin.protocol)://\(origin.host)" == address
        decisionHandler(isOurs && type == .microphone ? .grant : .deny)  // iOS still asks once
    }
}

struct WebPage: UIViewRepresentable {
    let page: Page

    func makeUIView(context: Context) -> WKWebView { page.web }

    func updateUIView(_ view: WKWebView, context: Context) {}
}