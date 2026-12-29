package com.openfall.app;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import org.vosk.Model;
import org.vosk.Recognizer;

import java.io.IOException;

/**
 * Finds "Hey OpenFall" in sound that arrives in small parts. The first guess comes at once, but
 * "They opened four" sounds nearly the same. So a second look at the last two seconds has to be
 * sure of each word. The computer has the same in core/wake.py.
 */
final class Ear implements AutoCloseable {
    static final int RATE = 16000;
    private static final String PHRASE = "hey open fall";
    // With similar phrases to choose from, it does not mistake them for the real one.
    private static final String GRAMMAR = "[\"" + PHRASE + "\", \"hey\", \"open\", \"fall\", "
            + "\"open the\", \"hey open the\", \"hey open all\", \"all\", \"file\", \"[unk]\"]";
    private static final double SURE = 0.95;
    private static final int MORE = RATE / 5;  // After the first guess
    private static final int LOOK = RATE * 2 + MORE;

    private final Model model;
    private final short[] last = new short[LOOK];  // The newest sound is at the end
    private Recognizer recognizer;
    private int left;  // Until the second look

    Ear(Model model) throws IOException {
        this.model = model;
        recognizer = new Recognizer(model, RATE, GRAMMAR);
    }

    /** Whether the phrase was just said. */
    boolean hears(short[] sound, int size) throws IOException {
        int kept = LOOK - size;
        System.arraycopy(last, size, last, 0, kept);
        System.arraycopy(sound, 0, last, kept, size);
        if (left > 0) {
            left -= size;
            if (left > 0) {
                return false;
            }
            recognizer.close();
            recognizer = new Recognizer(model, RATE, GRAMMAR);
            return isSure();
        }
        String text = recognizer.acceptWaveForm(sound, size)
                ? recognizer.getResult() : recognizer.getPartialResult();
        if (text.contains(PHRASE)) {
            left = MORE;
        }
        return false;
    }

    private boolean isSure() throws IOException {
        StringBuilder sure = new StringBuilder();
        try (Recognizer second = new Recognizer(model, RATE, GRAMMAR)) {
            second.setWords(true);
            second.acceptWaveForm(last, LOOK);
            JSONArray words = new JSONObject(second.getFinalResult()).optJSONArray("result");
            for (int i = 0; words != null && i < words.length(); i++) {
                JSONObject word = words.getJSONObject(i);
                if (word.getDouble("conf") >= SURE) {
                    sure.append(word.getString("word")).append(' ');
                }
            }
        } catch (JSONException unexpected) {
            return false;
        }
        return sure.toString().contains(PHRASE);
    }

    @Override
    public void close() {
        recognizer.close();
    }
}
