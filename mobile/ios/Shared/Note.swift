import CryptoKit
import Foundation

/// The computer has a new address after every start. It leaves an encrypted note about it at
/// a public service. See openfall/relay.py, which writes the notes.
enum Note {
    static let relay = "https://ntfy.sh"
    private static let nonceSize = 16
    private static let signSize = 32

    static func isAddress(_ text: String) -> Bool {
        text.range(of: #"^https://[a-z0-9-]+\.(?:trycloudflare\.com|[a-z0-9-]+\.ts\.net)$"#, options: .regularExpression) != nil
    }

    /// The address in a note, or nothing when somebody else wrote it.
    static func read(_ text: String, key hex: String) -> String? {
        guard let data = Data(base64Encoded: text), data.count > nonceSize + signSize,
              let bytes = decode(hex: hex) else { return nil }
        let key = SymmetricKey(data: bytes)
        let hidden = Data(data.dropLast(signSize))
        let sign = Data(data.suffix(signSize))
        guard HMAC<SHA256>.isValidAuthenticationCode(sign, authenticating: Data("sign".utf8) + hidden, using: key)
        else { return nil }
        let nonce = Data(hidden.prefix(nonceSize))
        var note = [UInt8](hidden.dropFirst(nonceSize))
        for start in stride(from: 0, to: note.count, by: signSize) {
            guard let number = UInt8(exactly: start / signSize) else { return nil }
            let block = Data("stream".utf8) + nonce + Data([number])
            let stream = [UInt8](HMAC<SHA256>.authenticationCode(for: block, using: key))
            for index in start..<min(start + signSize, note.count) {
                note[index] ^= stream[index - start]
            }
        }
        let content = try? JSONDecoder().decode([String: String].self, from: Data(note))
        guard let address = content?["address"], isAddress(address) else { return nil }
        return address
    }

    private static func decode(hex: String) -> Data? {
        let digits = Array(hex)
        guard digits.count % 2 == 0 else { return nil }
        var bytes = Data()
        for index in stride(from: 0, to: digits.count, by: 2) {
            guard let byte = UInt8(String(digits[index...index + 1]), radix: 16) else { return nil }
            bytes.append(byte)
        }
        return bytes
    }
}