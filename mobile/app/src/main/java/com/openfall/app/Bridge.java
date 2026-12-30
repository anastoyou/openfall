package com.openfall.app;

import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.WeakHashMap;

/**
 * What the page of the computer can ask of this app. The page calls it OpenFallApp, and hears
 * back through its function fromApp. See openfall/web/assistant.js. Both web views load pages
 * of the user's own computer only, so no other page ever sees this.
 */
final class Bridge implements Speech.Ear {
    interface Host {
        /** Ask Android for what is still missing: microphone, notifications, other apps. */
        void askPermissions();
    }

    // Samsung keeps the switches of installed apps on a page of their own. This opens it, but it
    // is not documented, so the usual page has to do where it is missing.
    private static final String SAMSUNG_PAGE = "com.samsung.accessibility.installed_service";
    // How Android's settings are told which row to scroll to and highlight
    private static final String ROW = ":settings:fragment_args_key";
    private static final String ROW_OF_PAGE = ":settings:show_fragment_args";

    // Touched by the main thread only
    private static final Set<Bridge> OPEN = Collections.newSetFromMap(new WeakHashMap<>());

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Context context;
    private final WebView web;
    private final Host host;  // Null in the small window
    private final Speech speech;

    Bridge(Context context, WebView web, Host host) {
        this.context = context;
        this.web = web;
        this.host = host;
        speech = new Speech(context, this);
        web.addJavascriptInterface(this, "OpenFallApp");
        OPEN.add(this);
    }

    void release() {
        OPEN.remove(this);
        speech.stop();
    }

    // To the page

    static JSONObject event(String type, Object... values) {
        try {
            JSONObject event = new JSONObject().put("type", type);
            for (int i = 0; i < values.length; i += 2) {
                event.put((String) values[i], values[i + 1]);
            }
            return event;
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    void tell(JSONObject event) {
        main.post(() -> web.evaluateJavascript("window.fromApp?.(" + event + ")", null));
    }

    /** All open pages show the switches, so all are told when one changes. */
    static void tellAbout(Context context) {
        new Handler(Looper.getMainLooper()).post(() -> {
            for (Bridge bridge : OPEN) {
                JSONObject about = bridge.describe();
                try {
                    bridge.tell(about.put("type", "about"));
                } catch (JSONException impossible) {
                    throw new IllegalStateException(impossible);
                }
            }
        });
    }

    private static boolean isSamsung() {
        return "samsung".equalsIgnoreCase(Build.MANUFACTURER);
    }

    /**
     * Since version 13, Android first blocks the switch for apps that are not from a store. An
     * app cannot ask whether that is so now, only how it was installed.
     */
    private boolean mayBeRestricted() {
        if (Build.VERSION.SDK_INT < 33) {
            return false;
        }
        try {
            return context.getPackageManager().getInstallSourceInfo(context.getPackageName())
                    .getPackageSource() != PackageInstaller.PACKAGE_SOURCE_STORE;
        } catch (PackageManager.NameNotFoundException impossible) {
            return true;
        }
    }

    private JSONObject describe() {
        // Only for the page of an older OpenFall, which has no guide
        String help = ControlService.isOn() || Build.VERSION.SDK_INT < 33 ? ""
                : "If Android calls the setting restricted, open the app info of OpenFall in "
                + "the phone’s settings, choose the three dots, then “Allow restricted "
                + "settings”, and try again.";
        try {
            return new JSONObject().put("popup", host == null)
                    .put("can_control", true)
                    .put("control", ControlService.isOn())
                    .put("control_name", context.getString(R.string.control_label))
                    .put("samsung", isSamsung())
                    .put("restricted", mayBeRestricted())
                    .put("assistant", AssistantService.isOn())
                    .put("wake", Choices.isOn(context, Choices.WAKE) && AssistantService.isOn())
                    .put("wake_note", WakeWord.note)
                    .put("pictures", Choices.isOn(context, Choices.PICTURES))
                    .put("speech", Speech.works(context))
                    .put("language", Locale.getDefault().toLanguageTag())
                    .put("help", help);
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    // From the page. These run on a thread of the web view.

    @JavascriptInterface
    public String about() {
        return describe().toString();
    }

    @JavascriptInterface
    public void set(String name, boolean on) {
        main.post(() -> {
            switch (name) {
                case "assistant":
                    if (on) {
                        turnOnAssistant();
                    } else {
                        AssistantService.turnOff(context);
                    }
                    break;
                case "control":
                    ask("control");
                    break;
                case "wake":
                    Choices.set(context, Choices.WAKE, on);
                    WakeWord.tryAgain();
                    if (on) {
                        turnOnAssistant();  // It listens there, so it needs the orb
                    }
                    AssistantService.update();
                    break;
                case "pictures":
                    Choices.set(context, Choices.PICTURES, on);
                    break;
                default:
                    break;
            }
            tellAbout(context);
        });
    }

    private void turnOnAssistant() {
        Choices.set(context, Choices.ASSISTANT, true);
        if (host != null) {
            host.askPermissions();  // It starts the assistant after the answers
        }
    }

    @JavascriptInterface
    public void ask(String what) {
        main.post(() -> {
            switch (what) {
                case "control":
                    openControl();
                    break;
                case "info":
                    openSettings(R.string.restricted_hint,
                            new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                    Uri.parse("package:" + context.getPackageName())));
                    break;
                default:
                    context.startActivity(new Intent(context, MainActivity.class)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                    break;
            }
            if (host == null) {
                AssistantService.closePopup();
            }
        });
    }

    /**
     * As near to our own switch as an app may go. The page with only that switch needs a
     * permission that Android gives to its own apps alone.
     */
    private void openControl() {
        String row = new ComponentName(context, ControlService.class).flattenToString();
        Bundle page = new Bundle();
        page.putString(ROW, row);
        Intent list = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
                .putExtra(ROW, row).putExtra(ROW_OF_PAGE, page);
        int hint = ControlService.isOn() ? R.string.control_off : R.string.control_on;
        if (isSamsung()) {
            openSettings(hint, new Intent(SAMSUNG_PAGE), list);
        } else {
            openSettings(hint, list);
        }
    }

    /** The first of these pages that this phone has, or else the start of its settings. */
    private void openSettings(int hint, Intent... pages) {
        List<Intent> all = new ArrayList<>(Arrays.asList(pages));
        all.add(new Intent(Settings.ACTION_SETTINGS));
        for (Intent page : all) {
            // Without the second flag, settings that are open already would stay where they are
            page.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK);
            try {
                context.startActivity(page);
                Toast.makeText(context, hint, Toast.LENGTH_LONG).show();
                return;
            } catch (ActivityNotFoundException | SecurityException notForUs) {
                // The next one
            }
        }
    }

    @JavascriptInterface
    public void listen(String language) {
        main.post(() -> {
            if (!Speech.mayListen(context)) {
                if (host != null) {
                    host.askPermissions();
                } else {
                    ask("app");
                }
                ended("Allow the microphone in the OpenFall app first.");
                return;
            }
            AssistantService.useMicrophone(true);
            speech.start(language);
            tell(event("listening"));
        });
    }

    @JavascriptInterface
    public void finish() {
        main.post(speech::finish);
    }

    void stopListening() {
        if (speech.isListening()) {
            speech.stop();
            ended("");
        }
    }

    @JavascriptInterface
    public void act(String ask) {
        JSONObject wish;
        try {
            wish = new JSONObject(ask);
        } catch (JSONException broken) {
            return;
        }
        ControlService.act(wish, answer -> tell(event("done", "answer", answer)));
    }

    @JavascriptInterface
    public void show(String state, String text) {
        if (host == null) {  // The window knows best, because it is always there
            main.post(() -> AssistantService.show(state, text));
        }
    }

    @JavascriptInterface
    public void open() {
        main.post(AssistantService::openPopup);
    }

    @JavascriptInterface
    public void close() {
        main.post(AssistantService::closePopup);
    }

    @JavascriptInterface
    public String apps() {
        try {
            return ControlService.appsWithPrivacy(context).toString();
        } catch (JSONException impossible) {
            return new JSONArray().toString();
        }
    }

    @JavascriptInterface
    public void hide(String app, boolean on) {
        Choices.setPrivate(context, app, on);
    }

    // Speech

    @Override
    public void heard(String text, boolean last, List<String> guesses) {
        if (last) {
            AssistantService.useMicrophone(false);
        }
        tell(event("heard", "text", text, "last", last, "guesses", new JSONArray(guesses)));
    }

    @Override
    public void level(float value) {
        AssistantService.level(value);
        tell(event("level", "value", value));
    }

    @Override
    public void ended(String problem) {
        AssistantService.useMicrophone(false);
        tell(event("ended", "problem", problem));
    }
}