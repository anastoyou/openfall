import SwiftUI

@main
struct OpenFallApp: App {
    @StateObject private var page = Page()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            MainView(page: page)
                .preferredColorScheme(.dark)
                .onChange(of: phase) {
                    if phase == .active { page.returned() }
                    if phase == .background { page.left() }
                }
                .onReceive(NotificationCenter.default.publisher(for: .talk)) { _ in
                    page.listenIfAsked()
                }
        }
    }
}

struct MainView: View {
    @ObservedObject var page: Page

    var body: some View {
        ZStack {
            Color(red: 0.07, green: 0.08, blue: 0.11).ignoresSafeArea()
            WebPage(page: page).ignoresSafeArea(.container, edges: .bottom)
            if let message = page.message {
                start(message)
            }
        }
        .sheet(isPresented: $page.isScanning) {
            Scanner { text in
                page.isScanning = false
                page.scanned(text)
            }
            .ignoresSafeArea()
        }
        .sheet(item: $page.saved) { file in
            SaveFile(file: file.url)
        }
    }

    private func start(_ message: String) -> some View {
        VStack(spacing: 20) {
            Text("OpenFall").font(.largeTitle.bold())
            Text(message).multilineTextAlignment(.center).foregroundStyle(.secondary)
            if page.canScan {
                Button("Scan the QR code") { page.isScanning = true }.buttonStyle(.borderedProminent)
            } else {
                ProgressView()
            }
            if page.canRetry {
                Button("Try again") { page.open() }
            }
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(red: 0.07, green: 0.08, blue: 0.11))
    }
}

/// Where a file from the computer goes. The person chooses.
struct SaveFile: UIViewControllerRepresentable {
    let file: URL

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [file], applicationActivities: nil)
    }

    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}