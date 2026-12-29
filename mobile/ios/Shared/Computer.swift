import Foundation
import Security

struct Problem: LocalizedError {
    let text: String
    var errorDescription: String? { text }
    init(_ text: String) { self.text = text }
}

/// How to reach the computer. The page in the app gets this when the QR code is scanned, and
/// passes it on. The keychain holds it, for the app and its share menu only.
struct Pairing: Codable, Equatable {
    var address: String
    var token = ""
    var topic = ""
    var key = ""

    private static let query: [CFString: Any] = [
        kSecClass: kSecClassGenericPassword,
        kSecAttrService: "OpenFall",
        kSecAttrAccount: "computer",
        kSecAttrAccessGroup: "group.com.openfall.app",
    ]

    static func load() -> Pairing? {
        var found: CFTypeRef?
        let wish = query.merging([kSecReturnData: true]) { $1 }
        guard SecItemCopyMatching(wish as CFDictionary, &found) == errSecSuccess,
              let data = found as? Data else { return nil }
        return try? JSONDecoder().decode(Pairing.self, from: data)
    }

    func save() {
        guard let data = try? JSONEncoder().encode(self) else { return }
        Pairing.forget()
        // Not in backups or on other devices. Siri may need it while the phone is locked.
        let item = Pairing.query.merging([
            kSecValueData: data,
            kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]) { $1 }
        SecItemAdd(item as CFDictionary, nil)
    }

    static func forget() {
        SecItemDelete(query as CFDictionary)
    }
}

/// Talks to OpenFall on the computer without the page, for Siri, Shortcuts and the share menu.
enum Computer {
    struct Sent: Decodable { let conversation: Int; let queued: Bool }
    private struct Item: Decodable { let type: String; let text: String? }
    private struct File: Decodable { let id: String }
    private struct Line: Decodable { let event: String; let message: String? }
    private struct Code: Decodable { let code: String }
    private struct Refusal: Decodable { let detail: String }

    static let notPaired = Problem("Open the OpenFall app first and scan the QR code of your computer.")
    private static let noAnswer = Problem(
        "Your computer did not answer. Check that it is on and OpenFall is running. After a restart it can take ten minutes.")

    private static func ask(_ pairing: Pairing, _ method: String, _ path: String, body: Data? = nil,
                            file: URL? = nil, name: String = "") async throws -> Data {
        guard let url = URL(string: pairing.address + "/api/" + path) else { throw notPaired }
        var request = URLRequest(url: url, timeoutInterval: file == nil ? 12 : 300)
        request.httpMethod = method
        request.setValue(pairing.token, forHTTPHeaderField: "X-OpenFall-Token")
        let data: Data, response: URLResponse
        if let file {
            request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
            request.setValue(name.addingPercentEncoding(withAllowedCharacters: .alphanumerics),
                             forHTTPHeaderField: "X-File-Name")
            (data, response) = try await URLSession.shared.upload(for: request, fromFile: file)
        } else {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = body
            (data, response) = try await URLSession.shared.data(for: request)
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if status == 200 { return data }
        if let refusal = try? JSONDecoder().decode(Refusal.self, from: data) { throw Problem(refusal.detail) }
        throw URLError(.cannotConnectToHost)  // Cloudflare answered, not the computer
    }

    /// Asks the computer, and looks for its new address when it is no longer where it was.
    static func ask(_ method: String, _ path: String, body: Data? = nil, file: URL? = nil,
                    name: String = "") async throws -> Data {
        guard var pairing = Pairing.load(), !pairing.token.isEmpty else { throw notPaired }
        do {
            return try await ask(pairing, method, path, body: body, file: file, name: name)
        } catch let error as URLError {
            // After a timeout it may have arrived, and a task must not start twice.
            guard error.code != .timedOut, let address = try? await newAddress(pairing),
                  address != pairing.address else { throw noAnswer }
            pairing.address = address
            pairing.save()
            do {
                return try await ask(pairing, method, path, body: body, file: file, name: name)
            } catch is URLError {
                throw noAnswer
            }
        }
    }

    static func newAddress(_ pairing: Pairing) async throws -> String? {
        guard !pairing.topic.isEmpty,
              let url = URL(string: "\(Note.relay)/\(pairing.topic)/json?poll=1&since=latest") else { return nil }
        let (data, _) = try await URLSession.shared.data(for: URLRequest(url: url, timeoutInterval: 12))
        let lines = String(decoding: data, as: UTF8.self).split(separator: "\n")
            .compactMap { try? JSONDecoder().decode(Line.self, from: Data($0.utf8)) }
        guard let message = lines.last(where: { $0.event == "message" })?.message else { return nil }
        return Note.read(message, key: pairing.key)
    }

    /// The link that opens the page at the computer's new address, with a code for this phone.
    static func newLink(_ pairing: Pairing) async -> String? {
        guard let address = try? await newAddress(pairing), let url = URL(string: address + "/api/move") else {
            return nil
        }
        var request = URLRequest(url: url, timeoutInterval: 12)
        request.httpMethod = "POST"
        request.httpBody = Data(pairing.token.utf8)
        guard let (data, response) = try? await URLSession.shared.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let code = try? JSONDecoder().decode(Code.self, from: data).code else { return nil }
        return "\(address)/#\(code)"
    }

    static func send(_ text: String, files: [String] = []) async throws -> Sent {
        let body = try JSONSerialization.data(withJSONObject: ["text": text, "files": files, "on": "computer"])
        return try JSONDecoder().decode(Sent.self, from: await ask("POST", "chat", body: body))
    }

    static func upload(_ file: URL, name: String) async throws -> String {
        try JSONDecoder().decode(File.self, from: await ask("POST", "files", file: file, name: name)).id
    }

    /// The answer, or nothing when the task takes longer than Siri waits.
    static func answer(to sent: Sent, within seconds: TimeInterval) async throws -> String? {
        let end = Date().addingTimeInterval(seconds)
        while Date() < end {
            try await Task.sleep(for: .seconds(1))
            let data = try await ask("GET", "conversations/\(sent.conversation)")
            let last = try JSONDecoder().decode([Item].self, from: data).last
            if let last, last.type == "reply" { return last.text }
        }
        return nil
    }
}