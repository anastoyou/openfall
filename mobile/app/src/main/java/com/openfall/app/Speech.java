package com.openfall.app;

import android.Manifest;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** Writes down what the user says while they speak, with the phone's own recognition. */
final class Speech implements RecognitionListener {
    interface Ear {
        void heard(String text, boolean last, List<String> guesses);

        void level(float value);

        /** It ended without words. The problem is empty when nobody spoke. */
        void ended(String problem);
    }

    // Speech services should notice silence themselves, but some never do.
    private static final int NOBODY_SPEAKS_MS = 8000;
    private static final int PAUSE_MS = 3000;
    private static final int LAST_WORDS_MS = 4000;
    private static final int NOT_SUPPORTED = 12;  // Constants of Android 12
    private static final int NOT_DOWNLOADED = 13;

    private final Context context;
    private final Ear ear;
    private final Handler clock = new Handler(Looper.getMainLooper());
    private SpeechRecognizer recognizer;
    private String soFar = "";

    Speech(Context context, Ear ear) {
        this.context = context;
        this.ear = ear;
    }

    static boolean works(Context context) {
        return SpeechRecognizer.isRecognitionAvailable(context);
    }

    static boolean mayListen(Context context) {
        return context.checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED;
    }

    boolean isListening() {
        return recognizer != null;
    }

    void start(String language) {
        stop();
        soFar = "";
        recognizer = SpeechRecognizer.createSpeechRecognizer(context);
        recognizer.setRecognitionListener(this);
        Intent wish = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                        RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
                .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 5);
        if (!language.isEmpty()) {
            wish.putExtra(RecognizerIntent.EXTRA_LANGUAGE, language);
        }
        recognizer.startListening(wish);
        clock.postDelayed(this::finish, NOBODY_SPEAKS_MS);
    }

    /** The user has finished speaking. The words come right after this. */
    void finish() {
        if (recognizer != null) {
            recognizer.stopListening();
            clock.removeCallbacksAndMessages(null);
            clock.postDelayed(() -> end(Collections.emptyList(), ""), LAST_WORDS_MS);
        }
    }

    void stop() {
        clock.removeCallbacksAndMessages(null);
        if (recognizer != null) {
            recognizer.destroy();
            recognizer = null;
        }
    }

    private static List<String> words(Bundle results) {
        List<String> found = results == null ? null
                : results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        List<String> guesses = new ArrayList<>();
        for (String guess : found == null ? Collections.<String>emptyList() : found) {
            if (guess != null && !guess.trim().isEmpty()) {
                guesses.add(guess.trim());
            }
        }
        return guesses;
    }

    private void end(List<String> guesses, String problem) {
        if (recognizer == null) {
            return;
        }
        stop();
        if (guesses.isEmpty() && !soFar.isEmpty()) {
            guesses = Collections.singletonList(soFar);  // Some phones forget what they heard
        }
        if (guesses.isEmpty()) {
            ear.ended(problem);
        } else {
            ear.heard(guesses.get(0), true, guesses);
        }
    }

    @Override
    public void onPartialResults(Bundle results) {
        List<String> guesses = words(results);
        if (recognizer != null && !guesses.isEmpty() && !guesses.get(0).equals(soFar)) {
            soFar = guesses.get(0);
            clock.removeCallbacksAndMessages(null);
            clock.postDelayed(this::finish, PAUSE_MS);
            ear.heard(soFar, false, guesses);
        }
    }

    @Override
    public void onResults(Bundle results) {
        end(words(results), "");
    }

    @Override
    public void onError(int error) {
        end(Collections.emptyList(), problem(error));
    }

    private static String problem(int error) {
        switch (error) {
            case SpeechRecognizer.ERROR_NO_MATCH:
            case SpeechRecognizer.ERROR_SPEECH_TIMEOUT:
            case SpeechRecognizer.ERROR_CLIENT:
                return "";
            case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS:
                return "Allow the microphone for OpenFall in the phone’s settings.";
            case SpeechRecognizer.ERROR_NETWORK:
            case SpeechRecognizer.ERROR_NETWORK_TIMEOUT:
            case SpeechRecognizer.ERROR_SERVER:
                return "The phone’s speech service did not answer. Check the internet "
                        + "connection, or type your message.";
            case NOT_SUPPORTED:
            case NOT_DOWNLOADED:
                return "This phone cannot understand that language yet. Add it under the "
                        + "phone’s settings for voice typing, or choose another one.";
            default:
                return "The microphone could not be used. Another app may be using it.";
        }
    }

    @Override
    public void onRmsChanged(float loudness) {
        ear.level(Math.max(0, Math.min(1, loudness / 10)));
    }

    @Override
    public void onReadyForSpeech(Bundle params) {}

    @Override
    public void onBeginningOfSpeech() {}

    @Override
    public void onBufferReceived(byte[] buffer) {}

    @Override
    public void onEndOfSpeech() {}

    @Override
    public void onEvent(int type, Bundle params) {}
}