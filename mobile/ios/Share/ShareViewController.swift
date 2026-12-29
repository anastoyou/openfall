import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// OpenFall in the share menu of other apps: sends text, a link, pictures or files to the
/// computer together with what it should do with them.
final class ShareViewController: UIViewController {
    override func viewDidLoad() {
        super.viewDidLoad()
        let items = (extensionContext?.inputItems as? [NSExtensionItem] ?? []).flatMap { $0.attachments ?? [] }
        let form = ShareForm(items: items) { [weak self] in
            self?.extensionContext?.completeRequest(returningItems: nil)
        }
        let controller = UIHostingController(rootView: form)
        addChild(controller)
        controller.view.frame = view.bounds
        controller.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(controller.view)
        controller.didMove(toParent: self)
    }
}

private struct ShareForm: View {
    let items: [NSItemProvider]
    let close: () -> Void
    @State private var task = ""
    @State private var state = ""
    @State private var isSending = false
    @State private var isSent = false

    var body: some View {
        NavigationStack {
            Form {
                TextField("What should your computer do with this?", text: $task, axis: .vertical)
                    .lineLimit(3...8)
                    .disabled(isSending || isSent)
                if !state.isEmpty {
                    Text(state).foregroundStyle(.secondary)
                }
            }
            .navigationTitle("OpenFall")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(isSent ? "Close" : "Cancel", action: close)
                }
                ToolbarItem(placement: .confirmationAction) {
                    if isSending {
                        ProgressView()
                    } else if !isSent {
                        Button("Send") { Task { await send() } }
                    }
                }
            }
        }
    }

    @MainActor
    private func send() async {
        isSending = true
        defer { isSending = false }
        do {
            var words = [task]
            var files: [String] = []
            for item in items {
                if let text = await Self.text(of: item) {
                    words.append(text)
                } else {
                    state = "Copying \(item.suggestedName ?? "the file")…"
                    files.append(try await Self.upload(item))
                }
            }
            let text = words.filter { !$0.isEmpty }.joined(separator: "\n\n")
            let sent = try await Computer.send(text, files: files)
            isSent = true
            state = sent.queued ? "Sent. It waits for the task that is running."
                : "Your computer is working on it. The answer is in the OpenFall app."
        } catch {
            state = error.localizedDescription
        }
    }

    /// A link or plain text. A file has none.
    private static func text(of item: NSItemProvider) async -> String? {
        if item.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) { return nil }
        if item.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            let url = try? await item.loadItem(forTypeIdentifier: UTType.url.identifier) as? URL
            return url?.absoluteString
        }
        if item.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            return try? await item.loadItem(forTypeIdentifier: UTType.plainText.identifier) as? String
        }
        return nil
    }

    private static func upload(_ item: NSItemProvider) async throws -> String {
        // iOS deletes its copy as soon as the block ends, so this keeps another one.
        let copy: URL = try await withCheckedThrowingContinuation { result in
            _ = item.loadFileRepresentation(forTypeIdentifier: UTType.data.identifier) { url, error in
                do {
                    guard let url else { throw error ?? Problem("The file could not be read.") }
                    let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
                    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
                    let copy = folder.appendingPathComponent(url.lastPathComponent)
                    try FileManager.default.copyItem(at: url, to: copy)
                    result.resume(returning: copy)
                } catch {
                    result.resume(throwing: error)
                }
            }
        }
        defer { try? FileManager.default.removeItem(at: copy.deletingLastPathComponent()) }
        return try await Computer.upload(copy, name: copy.lastPathComponent)
    }
}