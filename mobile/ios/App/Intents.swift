import AppIntents

/// "Hey Siri, ask OpenFall". Also an action in the Shortcuts app, whose result others can use.
struct AskComputer: AppIntent {
    static var title: LocalizedStringResource = "Ask OpenFall"
    static var description = IntentDescription("Gives your computer a task and tells you the answer.")

    @Parameter(title: "Task", requestValueDialog: "What should your computer do?")
    var task: String

    static var parameterSummary: some ParameterSummary {
        Summary("Ask OpenFall to \(\.$task)")
    }

    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let sent = try await Computer.send(task)
        let note = sent.queued ? "It waits for the task that is running." : "Your computer is working on it."
        // Siri gives up after half a minute. The task does not.
        let answer = try await sent.queued ? nil : Computer.answer(to: sent, within: 20)
        let text = answer ?? note + " Open OpenFall to see the answer or a question."
        return .result(value: text, dialog: "\(text)")
    }
}

/// Opens the app and listens. For the Action Button, the Home Screen or a tap on the back.
struct TalkToComputer: AppIntent {
    static var title: LocalizedStringResource = "Talk to OpenFall"
    static var description = IntentDescription("Opens OpenFall and listens.")
    static var openAppWhenRun = true

    @MainActor
    func perform() async throws -> some IntentResult {
        Page.listenAtStart = true
        NotificationCenter.default.post(name: .talk, object: nil)
        return .result()
    }
}

struct StopComputer: AppIntent {
    static var title: LocalizedStringResource = "Stop the task"
    static var description = IntentDescription("Stops what your computer is doing for you.")

    func perform() async throws -> some IntentResult & ProvidesDialog {
        _ = try await Computer.ask("POST", "stop")
        return .result(dialog: "Stopped.")
    }
}

struct Phrases: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskComputer(), phrases: [
            "Ask \(.applicationName)",
            "Ask \(.applicationName) something",
            "Give \(.applicationName) a task",
        ], shortTitle: "Ask OpenFall", systemImageName: "bubble.left")
        AppShortcut(intent: TalkToComputer(), phrases: [
            "Talk to \(.applicationName)",
            "Open \(.applicationName) and listen",
        ], shortTitle: "Talk to OpenFall", systemImageName: "mic")
        AppShortcut(intent: StopComputer(), phrases: [
            "Stop \(.applicationName)",
            "Stop the \(.applicationName) task",
        ], shortTitle: "Stop the task", systemImageName: "stop")
    }
}

extension Notification.Name {
    static let talk = Notification.Name("talk")
}