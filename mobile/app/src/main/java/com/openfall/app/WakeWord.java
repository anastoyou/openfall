package com.openfall.app;

import android.annotation.SuppressLint;
import android.content.Context;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.Handler;
import android.os.Looper;

import org.vosk.Model;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Waits for "Hey OpenFall". Vosk recognises it on the phone itself, so the sound goes nowhere
 * and is not kept. Its speech model is downloaded once, when the user turns this on.
 */
final class WakeWord {
    private static final String NAME = "vosk-model-small-en-us-0.15";
    private static final String MODEL = "https://alphacephei.com/vosk/models/" + NAME + ".zip";
    private static final int MODEL_SIZE = 41205931;
    private static final String MODEL_SHA256 =
            "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498";
    private static final int RATE = Ear.RATE;

    /** Shown in the settings while it is not ready. */
    static volatile String note = "";
    private static volatile boolean failed;

    private final Context context;
    private final Runnable heard;
    private final Handler main = new Handler(Looper.getMainLooper());
    private Listener listener;
    private Thread preparing;
    private Model model;
    private boolean closed;

    WakeWord(Context context, Runnable heard) {
        this.context = context;
        this.heard = heard;
    }

    /** After a failed download, only the user starts another one. */
    static void tryAgain() {
        failed = false;
    }

    // The main thread calls these

    void start() {
        if (listener != null && listener.isAlive() && listener.on) {
            return;
        }
        if (model != null) {
            listener = new Listener(model);
            listener.start();
        } else if (preparing == null && !failed) {
            preparing = new Thread(this::prepare, "wake word model");
            preparing.start();
        }
    }

    /** Returns when the microphone is free. */
    void stop() {
        if (listener != null) {
            listener.on = false;
            try {
                listener.join(1000);
            } catch (InterruptedException stopped) {
                Thread.currentThread().interrupt();
            }
            listener = null;
        }
    }

    void close() {
        stop();
        closed = true;
        if (model != null) {
            model.close();
            model = null;
        }
    }

    // Getting the speech model

    private void say(String text) {
        note = text;
        Bridge.tellAbout(context);
    }

    private void prepare() {
        Model loaded = null;
        try {
            File folder = new File(context.getFilesDir(), NAME);
            if (!folder.isDirectory()) {
                download(folder);
            }
            say("Getting ready…");
            loaded = new Model(folder.getPath());
            say("");
        } catch (IOException | RuntimeException | UnsatisfiedLinkError problem) {
            failed = true;
            say("The speech model could not be prepared. Check the internet connection, then "
                    + "turn this off and on again.");
        }
        Model result = loaded;
        main.post(() -> {
            preparing = null;
            if (result != null && closed) {
                result.close();
            } else if (result != null) {
                model = result;
                AssistantService.update();
            }
        });
    }

    private void download(File folder) throws IOException {
        File zip = new File(context.getCacheDir(), "wake.zip");
        File partly = new File(context.getFilesDir(), "wake.partly");
        try {
            HttpURLConnection connection = (HttpURLConnection) new URL(MODEL).openConnection();
            connection.setConnectTimeout(15000);
            connection.setReadTimeout(30000);
            try (InputStream in = connection.getInputStream();
                 OutputStream out = new FileOutputStream(zip)) {
                MessageDigest digest = MessageDigest.getInstance("SHA-256");
                byte[] part = new byte[1 << 16];
                int done = 0;
                int shown = -1;
                for (int read; (read = in.read(part)) > 0 && done <= MODEL_SIZE; ) {
                    out.write(part, 0, read);
                    digest.update(part, 0, read);
                    done += read;
                    int percent = (int) (100L * done / MODEL_SIZE);
                    if (percent / 5 != shown) {
                        shown = percent / 5;
                        say("Downloading the speech model once, 39 MB: " + percent + "%");
                    }
                }
                StringBuilder sum = new StringBuilder();
                for (byte each : digest.digest()) {
                    sum.append(String.format("%02x", each));
                }
                if (!sum.toString().equals(MODEL_SHA256)) {
                    throw new IOException("The download is not the expected file");
                }
            } catch (NoSuchAlgorithmException impossible) {
                throw new IllegalStateException(impossible);
            } finally {
                connection.disconnect();
            }
            delete(partly);
            unpack(zip, partly);
            if (!new File(partly, NAME).renameTo(folder)) {
                throw new IOException("The speech model could not be saved");
            }
        } finally {
            zip.delete();
            delete(partly);
        }
    }

    private static void unpack(File zip, File folder) throws IOException {
        String inside = folder.getCanonicalPath() + File.separator;
        try (ZipInputStream in = new ZipInputStream(new FileInputStream(zip))) {
            byte[] part = new byte[1 << 16];
            for (ZipEntry entry; (entry = in.getNextEntry()) != null; ) {
                File file = new File(folder, entry.getName());
                if (!(file.getCanonicalPath() + File.separator).startsWith(inside)) {
                    throw new IOException("The speech model has a wrong path");
                }
                File parent = entry.isDirectory() ? file : file.getParentFile();
                if (!parent.isDirectory() && !parent.mkdirs()) {
                    throw new IOException("The speech model could not be saved");
                }
                if (!entry.isDirectory()) {
                    try (OutputStream out = new FileOutputStream(file)) {
                        for (int read; (read = in.read(part)) > 0; ) {
                            out.write(part, 0, read);
                        }
                    }
                }
            }
        }
    }

    private static void delete(File file) {
        File[] inside = file.listFiles();
        for (File each : inside == null ? new File[0] : inside) {
            delete(each);
        }
        file.delete();
    }

    // Listening

    private final class Listener extends Thread {
        private final Model model;
        private volatile boolean on = true;

        Listener(Model model) {
            super("wake word");
            this.model = model;
        }

        @Override
        @SuppressLint("MissingPermission")  // AssistantService has checked it
        public void run() {
            int size = Math.max(RATE / 5 * 2, AudioRecord.getMinBufferSize(RATE,
                    AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)) * 2;
            AudioRecord record = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, size);
            boolean found = false;
            try (Ear ear = new Ear(model)) {
                if (record.getState() != AudioRecord.STATE_INITIALIZED) {
                    return;
                }
                record.startRecording();
                short[] sound = new short[RATE / 10];
                while (on && !found) {
                    int read = record.read(sound, 0, sound.length);
                    if (read <= 0) {
                        return;
                    }
                    found = ear.hears(sound, read);
                }
            } catch (IOException | IllegalStateException unavailable) {
                return;  // Tried again at the next change, such as after a task
            } finally {
                record.release();
            }
            if (found && on) {
                main.post(heard);
            }
        }
    }
}