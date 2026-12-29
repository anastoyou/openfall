import AVFoundation
import Speech

/// Writes down what the user says while they speak, with Apple's own recognition.
@MainActor
final class Ear {
    static var works: Bool { SFSpeechRecognizer() != nil }

    var tell: ([String: Any]) -> Void = { _ in }

    // Apple's recognition goes on until it is told that the user has finished.
    private static let nobodySpeaks = Duration.seconds(8)
    private static let pause = Duration.seconds(2)
    private static let lastWords = Duration.seconds(4)

    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var timer: Task<Void, Never>?
    private var soFar = ""
    private var turn = 0  // Late answers of an earlier recording do not count

    func start(language: String) {
        stop()
        turn += 1
        let mine = turn
        Task {
            guard await Ear.mayListen() else {
                return ended("Allow the microphone and speech recognition for OpenFall in the iPhone’s settings.")
            }
            guard mine == turn else { return }
            let locale = Locale(identifier: language.isEmpty ? Locale.preferredLanguages.first ?? "en-US" : language)
            guard let recognizer = SFSpeechRecognizer(locale: locale) else {
                return ended("This iPhone cannot understand that language. Choose another one.")
            }
            guard recognizer.isAvailable else {
                return ended("Speech recognition did not answer. Check the internet connection, or type your message.")
            }
            do {
                try listen(with: recognizer)
                tell(["type": "listening"])
            } catch {
                ended("The microphone could not be used. Another app may be using it.")
            }
        }
    }

    /// The user has finished speaking. The words come right after this.
    func finish() {
        guard request != nil else { return }
        quiet()
        request?.endAudio()
        after(Ear.lastWords) { $0.end([]) }
    }

    private func stop() {
        turn += 1
        timer?.cancel()
        quiet()
        task?.cancel()
        task = nil
        request = nil
        soFar = ""
    }

    private func quiet() {
        guard engine.isRunning else { return }
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
        // So that the answer comes from the loud speaker again
        try? AVAudioSession.sharedInstance().setCategory(.playback)
    }

    private static func mayListen() async -> Bool {
        guard await AVAudioApplication.requestRecordPermission() else { return false }
        return await withCheckedContinuation { result in
            SFSpeechRecognizer.requestAuthorization { result.resume(returning: $0 == .authorized) }
        }
    }

    private func listen(with recognizer: SFSpeechRecognizer) throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .measurement, options: [.duckOthers, .defaultToSpeaker])
        try session.setActive(true, options: .notifyOthersOnDeactivation)
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.addsPunctuation = true
        self.request = request
        let input = engine.inputNode
        input.installTap(onBus: 0, bufferSize: 2048, format: input.outputFormat(forBus: 0)) { [weak self] sound, _ in
            request.append(sound)
            let level = Ear.level(of: sound)
            Task { @MainActor in self?.tell(["type": "level", "value": level]) }
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)
            self.request = nil
            throw error
        }
        let mine = turn
        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            let guesses = result?.transcriptions.map(\.formattedString).filter { !$0.isEmpty } ?? []
            let isLast = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in
                guard let self, self.turn == mine else { return }
                self.understood(guesses, isLast: isLast, failed: failed)
            }
        }
        after(Ear.nobodySpeaks) { $0.finish() }
    }

    private nonisolated static func level(of sound: AVAudioPCMBuffer) -> Double {
        guard let samples = sound.floatChannelData?[0], sound.frameLength > 0 else { return 0 }
        var sum: Float = 0
        for index in 0..<Int(sound.frameLength) {
            sum += samples[index] * samples[index]
        }
        return min(1, Double((sum / Float(sound.frameLength)).squareRoot()) * 8)
    }

    private func understood(_ guesses: [String], isLast: Bool, failed: Bool) {
        if isLast || failed {
            end(guesses)
        } else if let first = guesses.first, first != soFar {
            soFar = first
            tell(["type": "heard", "text": first, "last": false, "guesses": guesses])
            after(Ear.pause) { $0.finish() }
        }
    }

    private func end(_ guesses: [String]) {
        guard request != nil else { return }
        let words = guesses.isEmpty && !soFar.isEmpty ? [soFar] : guesses
        stop()
        if let first = words.first {
            tell(["type": "heard", "text": first, "last": true, "guesses": Array(words.prefix(5))])
        } else {
            ended("")
        }
    }

    private func ended(_ problem: String) {
        tell(["type": "ended", "problem": problem])
    }

    private func after(_ time: Duration, _ work: @escaping @MainActor (Ear) -> Void) {
        timer?.cancel()
        timer = Task { [weak self] in
            try? await Task.sleep(for: time)
            guard !Task.isCancelled, let self else { return }
            work(self)
        }
    }
}