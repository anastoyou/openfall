package com.openfall.app;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.app.KeyguardManager;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Bitmap;
import android.graphics.Path;
import android.graphics.Point;
import android.graphics.Rect;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Base64;
import android.view.Display;
import android.view.ViewConfiguration;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityNodeInfo.AccessibilityAction;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

/**
 * Does on this phone what the AI on the computer asks for, one action at a time. Each answer
 * tells what is on the screen afterwards. It works only while the user has turned it on in
 * the settings of Android, and stops at once when they press Stop.
 */
public class ControlService extends AccessibilityService {
    private static final Set<String> LINKS = new HashSet<>(Arrays.asList(
            "http", "https", "tel", "sms", "smsto", "mailto", "geo", "market"));
    private static final Set<String> LEAVE = new HashSet<>(Arrays.asList(
            "screen", "apps", "wait", "open_app", "open_link"));
    private static final int QUIET_MS = 350;
    private static final int LONGEST_MS = 2500;
    private static final int LATE_MS = 1200;  // Some apps show nothing at first after a tap
    private static final int PICTURE_SIDE = 1280;
    private static final int SCREENSHOT_TOO_SOON = 3;  // Constants of Android 11 and 14
    private static final int SCREENSHOT_SECURE = 6;

    /** Something the AI can act on, in its own words. */
    private static class Refused extends Exception {
        Refused(String text) {
            super(text);
        }
    }

    /** The AI gets the new list with this, so that it can choose again. */
    private static final class Changed extends Refused {
        final JSONObject screen;

        Changed(JSONObject screen) {
            super("The screen has changed, and that is no longer there. Nothing was done. This "
                    + "is there now:");
            this.screen = screen;
        }
    }

    private static volatile ControlService instance;
    private static volatile String current = "";
    private static volatile String halted = "";  // The task that the user stopped here

    private HandlerThread thread;
    private Handler worker;
    private volatile long lastEvent;
    private ScreenReader told;  // The list that the AI knows
    private ScreenReader now;  // Right before the action

    static boolean isOn() {
        return instance != null;
    }

    /** Nothing more of the running task is done on this phone. */
    static void halt() {
        halted = current;
    }

    static void act(JSONObject ask, Consumer<JSONObject> answer) {
        ControlService service = instance;
        if (service == null) {
            answer.accept(result(ask, false, "The user has turned off “Control this phone”.", null));
            return;
        }
        service.worker.post(() -> answer.accept(service.answer(ask)));
    }

    // Life cycle

    @Override
    protected void onServiceConnected() {
        thread = new HandlerThread("hands");
        thread.start();
        worker = new Handler(thread.getLooper());
        instance = this;
        Bridge.tellAbout(this);
    }

    @Override
    public boolean onUnbind(Intent intent) {
        end();
        return super.onUnbind(intent);
    }

    @Override
    public void onDestroy() {
        end();
        super.onDestroy();
    }

    private void end() {
        if (instance == this) {
            halt();
            instance = null;
            thread.quitSafely();
            Bridge.tellAbout(this);
        }
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        lastEvent = SystemClock.uptimeMillis();
    }

    @Override
    public void onInterrupt() {}

    // One action

    private static JSONObject result(JSONObject ask, boolean ok, String text, JSONObject screen) {
        try {
            return new JSONObject().put("id", ask.optString("id")).put("ok", ok)
                    .put("text", text).putOpt("screen", screen);
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private JSONObject answer(JSONObject ask) {
        try {
            current = ask.optString("task");
            requireAllowed();
            requireAwake();
            String action = ask.getString("action");
            if (!action.equals("screen") && !action.equals("apps")) {
                AssistantService.makeRoom(this);
            }
            ScreenReader before = now = null;
            if (!LEAVE.contains(action)) {
                before = now = new ScreenReader(this).read();
                boolean leaves = action.equals("press") && !ask.optString("key").equals("enter");
                if ((before.isPrivate || before.isOurs) && !leaves) {
                    throw new Refused(before.isPrivate
                            ? "The user made this app private. Go home or open another app."
                            : "You cannot use OpenFall itself. Open the app you need.");
                }
            }
            String text = run(action, ask);
            requireAllowed();
            if (action.equals("apps")) {
                return result(ask, true, text, null);
            }
            String picture = "";
            if (ask.optBoolean("picture")) {
                picture = picture();
            } else if (!action.equals("screen") && !action.equals("wait")) {
                settle();
            }
            ScreenReader after = new ScreenReader(this).read();
            long began = SystemClock.uptimeMillis();
            boolean same = isSame(before, after);
            while ((same || after.isEmpty())
                    && SystemClock.uptimeMillis() - began < (same ? LATE_MS : LONGEST_MS)) {
                SystemClock.sleep(200);
                requireAllowed();
                after = new ScreenReader(this).read();
                same = isSame(before, after);
            }
            told = after;
            if (same) {
                text += " Nothing in the list has changed.";
            }
            return result(ask, true, text, after.json()).put("picture", picture);
        } catch (Refused refused) {
            JSONObject screen = null;
            if (refused instanceof Changed) {
                told = now;
                screen = ((Changed) refused).screen;
            }
            return result(ask, false, refused.getMessage(), screen);
        } catch (JSONException | RuntimeException problem) {
            return result(ask, false, "The phone could not do that: " + problem, null);
        }
    }

    private static boolean isSame(ScreenReader before, ScreenReader after) {
        return before != null && before.signature().equals(after.signature());
    }

    private void requireAllowed() throws Refused {
        if (instance != this || (!current.isEmpty() && current.equals(halted))) {
            throw new Refused("The user stopped this task on the phone. Do not go on.");
        }
    }

    private void requireAwake() throws Refused {
        if (!getSystemService(PowerManager.class).isInteractive()
                || getSystemService(KeyguardManager.class).isKeyguardLocked()) {
            throw new Refused("The phone is locked. Ask the user to unlock it.");
        }
    }

    private String run(String action, JSONObject ask) throws JSONException, Refused {
        switch (action) {
            case "screen":
                return "";
            case "tap":
                return tap(node(ask, true), ask.optBoolean("hold"));
            case "tap_at":
                touch(place(ask, "x", "y"), null, ask.optBoolean("hold")
                        ? ViewConfiguration.getLongPressTimeout() + 200 : 60);
                return "Tapped.";
            case "swipe":
                touch(place(ask, "from_x", "from_y"), place(ask, "to_x", "to_y"), 350);
                return "Swiped.";
            case "type":
                return type(ask);
            case "press":
                return press(ask.getString("key"));
            case "scroll":
                return scroll(ask);
            case "open_app":
                return openApp(ask.getString("name"));
            case "open_link":
                return openLink(ask.getString("link"));
            case "wait":
                return waitFor(ask.getInt("seconds"), ask.optString("text"));
            case "apps":
                return apps(ask.optString("search"));
            default:
                throw new Refused("This OpenFall app is too old for that. Ask the user to "
                        + "update it.");
        }
    }

    // Finding and touching

    private AccessibilityNodeInfo node(JSONObject ask, boolean sameWords)
            throws JSONException, Refused {
        AccessibilityNodeInfo node =
                told == null ? null : now.find(told, ask.optInt("element"), sameWords);
        if (node == null || !node.refresh() || !node.isVisibleToUser()) {
            throw new Changed(now.json());
        }
        return node;
    }

    private Point place(JSONObject ask, String x, String y) throws JSONException {
        Point size = ScreenReader.screenSize(this);
        return new Point(ask.getInt(x) * (size.x - 1) / 1000, ask.getInt(y) * (size.y - 1) / 1000);
    }

    private String tap(AccessibilityNodeInfo node, boolean hold) throws Refused {
        if (!node.isEnabled()) {
            throw new Refused("That is disabled at the moment.");
        }
        int action = hold ? AccessibilityNodeInfo.ACTION_LONG_CLICK
                : AccessibilityNodeInfo.ACTION_CLICK;
        for (AccessibilityNodeInfo part = node; part != null; part = part.getParent()) {
            if (hold ? part.isLongClickable() : part.isClickable()) {
                if (part.performAction(action)) {
                    return "Tapped.";
                }
                break;
            }
        }
        Rect box = new Rect();
        Point size = ScreenReader.screenSize(this);
        node.getBoundsInScreen(box);
        if (!box.intersect(0, 0, size.x, size.y)) {
            throw new Refused("That is outside the screen. Scroll to it first.");
        }
        touch(new Point(box.centerX(), box.centerY()), null,
                hold ? ViewConfiguration.getLongPressTimeout() + 200 : 60);
        return "Tapped.";
    }

    private void touch(Point from, Point to, long milliseconds) throws Refused {
        Path path = new Path();
        path.moveTo(from.x, from.y);
        if (to != null) {
            path.lineTo(to.x, to.y);
        }
        GestureDescription gesture = new GestureDescription.Builder()
                .addStroke(new GestureDescription.StrokeDescription(path, 0, milliseconds))
                .build();
        CountDownLatch done = new CountDownLatch(1);
        boolean[] worked = {false};
        AssistantService.letTouchesThrough(this, true);
        try {
            requireAllowed();
            dispatchGesture(gesture, new GestureResultCallback() {
                @Override
                public void onCompleted(GestureDescription description) {
                    worked[0] = true;
                    done.countDown();
                }

                @Override
                public void onCancelled(GestureDescription description) {
                    done.countDown();
                }
            }, null);
            await(done, milliseconds + 2000);
        } finally {
            AssistantService.letTouchesThrough(this, false);
        }
        if (!worked[0]) {
            throw new Refused("The touch was interrupted, perhaps by the user. Look at the "
                    + "screen again.");
        }
    }

    private static boolean await(CountDownLatch latch, long milliseconds) {
        try {
            return latch.await(milliseconds, TimeUnit.MILLISECONDS);
        } catch (InterruptedException stopped) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    /** Until the screen has been quiet for a moment. Some never are. */
    private void settle() throws Refused {
        long began = SystemClock.uptimeMillis();
        while (SystemClock.uptimeMillis() - began < LONGEST_MS) {
            SystemClock.sleep(50);
            requireAllowed();
            long quietSince = Math.max(began, lastEvent);
            if (SystemClock.uptimeMillis() - quietSince > QUIET_MS) {
                return;
            }
        }
    }

    // Text and keys

    private String type(JSONObject ask) throws JSONException, Refused {
        AccessibilityNodeInfo field;
        if (ask.optInt("element") > 0) {
            field = node(ask, true);
            if (!field.isFocused()) {
                field.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
                field.performAction(AccessibilityNodeInfo.ACTION_CLICK);
                settle();
                field.refresh();
            }
        } else {
            field = findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
        }
        if (field == null || !field.isEditable()) {
            AccessibilityNodeInfo focused = findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
            if (focused == null || !focused.isEditable()) {
                throw new Refused("There is no text field with the cursor. Tap a field first.");
            }
            field = focused;  // Tapping a search bar often opens another field
        }
        if (field.isPassword()) {
            throw new Refused("This is a password field. Ask the user to type it.");
        }
        String text = ask.getString("text");
        CharSequence there = field.isShowingHintText() ? null : field.getText();
        if (!ask.optBoolean("replace") && there != null) {
            text = there + text;
        }
        Bundle values = new Bundle();
        values.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        if (!field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, values)) {
            throw new Refused("This field does not take text from other apps. Ask the user to "
                    + "type it.");
        }
        return "Typed. It has not been sent.";
    }

    private String press(String key) throws Refused {
        int action;
        switch (key) {
            case "back":
                action = GLOBAL_ACTION_BACK;
                break;
            case "home":
                action = GLOBAL_ACTION_HOME;
                break;
            case "recents":
                action = GLOBAL_ACTION_RECENTS;
                break;
            case "notifications":
                action = GLOBAL_ACTION_NOTIFICATIONS;
                break;
            case "quick_settings":
                action = GLOBAL_ACTION_QUICK_SETTINGS;
                break;
            default:
                return enter();
        }
        if (!performGlobalAction(action)) {
            throw new Refused("Android did not do that.");
        }
        return "Pressed " + key.replace('_', ' ') + ".";
    }

    private String enter() throws Refused {
        AccessibilityNodeInfo field = findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
        if (Build.VERSION.SDK_INT < 30 || field == null || !field.performAction(
                AccessibilityAction.ACTION_IME_ENTER.getId())) {
            throw new Refused("Enter does not work here. Tap the button for searching or "
                    + "sending instead.");
        }
        return "Pressed Enter.";
    }

    private String scroll(JSONObject ask) throws JSONException, Refused {
        String way = ask.getString("direction");
        boolean upright = way.equals("down") || way.equals("up");
        AccessibilityNodeInfo chosen = ask.optInt("element") > 0 ? node(ask, false) : null;
        AccessibilityNodeInfo area = chosen;
        while (area != null && !scrolls(area, upright)) {
            area = area.getParent();
        }
        if (chosen == null) {
            area = largestScrollable(upright);
        }
        if (area != null) {
            boolean forward = way.equals("down") || way.equals("right");
            AccessibilityAction exact = way.equals("down") ? AccessibilityAction.ACTION_SCROLL_DOWN
                    : way.equals("up") ? AccessibilityAction.ACTION_SCROLL_UP
                    : way.equals("right") ? AccessibilityAction.ACTION_SCROLL_RIGHT
                    : AccessibilityAction.ACTION_SCROLL_LEFT;
            if (area.getActionList().contains(exact) && area.performAction(exact.getId())
                    || upright && area.performAction(forward
                    ? AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
                    : AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)) {
                return "Scrolled " + way + ".";
            }
        }
        // A finger works also where the app does not say that it can scroll.
        Point size = ScreenReader.screenSize(this);
        Rect box = new Rect(0, 0, size.x, size.y);
        if (area != null || chosen != null) {
            Rect part = new Rect();
            (area != null ? area : chosen).getBoundsInScreen(part);
            box = part.intersect(box) ? part : box;
        }
        int x = Math.round(box.width() * 0.3f);
        int y = Math.round(box.height() * 0.3f);
        int side = way.equals("right") ? 1 : way.equals("left") ? -1 : 0;
        int height = way.equals("down") ? 1 : way.equals("up") ? -1 : 0;
        touch(new Point(box.centerX() + side * x, box.centerY() + height * y),
                new Point(box.centerX() - side * x, box.centerY() - height * y), 400);
        return "Scrolled " + way + ".";
    }

    /**
     * Whether an area scrolls up and down, or sideways. Tabs are often the largest area, and
     * "forward" would open the next tab there instead of showing what comes below.
     */
    private static boolean scrolls(AccessibilityNodeInfo area, boolean upright) {
        if (!area.isScrollable()) {
            return false;
        }
        List<AccessibilityAction> can = area.getActionList();
        boolean up = can.contains(AccessibilityAction.ACTION_SCROLL_UP)
                || can.contains(AccessibilityAction.ACTION_SCROLL_DOWN);
        boolean side = can.contains(AccessibilityAction.ACTION_SCROLL_LEFT)
                || can.contains(AccessibilityAction.ACTION_SCROLL_RIGHT);
        if (up || side) {
            return upright ? up : side;
        }
        AccessibilityNodeInfo.CollectionInfo items = area.getCollectionInfo();
        int rows = items == null ? 0 : items.getRowCount();
        int columns = items == null ? 0 : items.getColumnCount();
        if (rows > 1 || columns > 1) {
            return upright == rows > 1;
        }
        String type = String.valueOf(area.getClassName());
        return upright != (type.contains("Pager") || type.contains("HorizontalScroll"));
    }

    private AccessibilityNodeInfo largestScrollable(boolean upright) {
        AccessibilityNodeInfo best = null;
        long most = 0;
        for (AccessibilityNodeInfo node : now.nodes) {
            if (!scrolls(node, upright)) {
                continue;
            }
            Rect box = new Rect();
            node.getBoundsInScreen(box);
            long area = (long) box.width() * box.height();
            if (area > most) {
                most = area;
                best = node;
            }
        }
        return best;
    }

    // Apps and links

    /** Name and package of every app with an icon. */
    static Map<String, String> installedApps(Context context) {
        PackageManager manager = context.getPackageManager();
        Intent start = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
        Map<String, String> apps = new TreeMap<>(String.CASE_INSENSITIVE_ORDER);
        for (ResolveInfo item : manager.queryIntentActivities(start, 0)) {
            if (!item.activityInfo.packageName.equals(context.getPackageName())) {
                String name = item.loadLabel(manager).toString();
                String app = item.activityInfo.packageName;
                apps.put(apps.containsKey(name) && !app.equals(apps.get(name))
                        ? name + " (" + app + ")" : name, app);
            }
        }
        return apps;
    }

    private static String plain(String text) {
        return text.toLowerCase(Locale.ROOT).replaceAll("[\\s\\p{Punct}]+", " ").trim();
    }

    private String apps(String search) {
        List<String> found = new ArrayList<>();
        for (String name : installedApps(this).keySet()) {
            if (plain(name).contains(plain(search))) {
                found.add(name);
            }
        }
        return found.isEmpty() ? "No installed app has that name." : String.join(", ", found);
    }

    private String openApp(String name) throws Refused {
        Map<String, String> apps = installedApps(this);
        String wanted = plain(name);
        List<String> close = new ArrayList<>();
        String match = null;
        for (String each : apps.keySet()) {
            if (plain(each).equals(wanted)) {
                match = each;
            } else if (plain(each).contains(wanted) || wanted.contains(plain(each))) {
                close.add(each);
            }
        }
        if (match == null && close.size() == 1) {
            match = close.get(0);
        }
        if (match == null) {
            throw new Refused(close.isEmpty()
                    ? "No installed app is called " + name + ". Look with phone_apps."
                    : "Which one? " + String.join(", ", close));
        }
        String app = apps.get(match);
        if (Choices.privateApps(this).contains(app)) {
            throw new Refused("The user made this app private.");
        }
        Intent start = getPackageManager().getLaunchIntentForPackage(app);
        if (start == null) {
            throw new Refused(match + " cannot be opened.");
        }
        startActivity(start.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        waitForWindow(app);
        return "Opened " + match + ".";
    }

    private void waitForWindow(String app) throws Refused {
        long end = SystemClock.uptimeMillis() + 5000;
        while (SystemClock.uptimeMillis() < end) {
            requireAllowed();
            AccessibilityNodeInfo root = getRootInActiveWindow();
            if (root != null && app.contentEquals(String.valueOf(root.getPackageName()))) {
                return;
            }
            SystemClock.sleep(100);
        }
    }

    private String openLink(String link) throws Refused {
        Uri uri = Uri.parse(link.trim());
        String scheme = String.valueOf(uri.getScheme()).toLowerCase(Locale.ROOT);
        if (!LINKS.contains(scheme)) {
            throw new Refused("That kind of link cannot be opened.");
        }
        Intent open = new Intent(scheme.equals("tel") ? Intent.ACTION_DIAL
                : scheme.startsWith("sms") || scheme.equals("mailto") ? Intent.ACTION_SENDTO
                : Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        ResolveInfo handler = getPackageManager().resolveActivity(open, 0);
        if (handler != null
                && Choices.privateApps(this).contains(handler.activityInfo.packageName)) {
            throw new Refused("The user made the app for this link private.");
        }
        try {
            startActivity(open);
        } catch (ActivityNotFoundException nobody) {
            throw new Refused("No app on this phone opens that link.");
        }
        SystemClock.sleep(600);
        return "Opened the link.";
    }

    private String waitFor(int seconds, String text) throws Refused, JSONException {
        long end = SystemClock.uptimeMillis() + Math.min(seconds, 30) * 1000L;
        String wanted = text.toLowerCase(Locale.ROOT);
        while (SystemClock.uptimeMillis() < end) {
            SystemClock.sleep(250);
            requireAllowed();
            if (!wanted.isEmpty() && new ScreenReader(this).read().signature()
                    .toLowerCase(Locale.ROOT).contains(wanted)) {
                return "It is there now.";
            }
        }
        return wanted.isEmpty() ? "Waited." : "It did not appear in " + seconds + " seconds.";
    }

    // Pictures

    private String picture() throws Refused {
        if (!Choices.isOn(this, Choices.PICTURES)) {
            throw new Refused("The user does not allow pictures of the screen. Work with the "
                    + "list.");
        }
        if (Build.VERSION.SDK_INT < 30) {
            throw new Refused("Pictures of the screen need Android 11. Work with the list.");
        }
        ScreenReader now;
        try {
            now = new ScreenReader(this).read();
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
        if (now.isPrivate) {
            throw new Refused("The user made this app private, so there is no picture.");
        }
        AssistantService.hide(this, true);
        try {
            SystemClock.sleep(120);  // Until the orb is really gone
            for (int tries = 0; ; tries++) {
                int[] problem = {0};
                Bitmap[] shot = {null};
                CountDownLatch done = new CountDownLatch(1);
                takeScreenshot(Display.DEFAULT_DISPLAY, Runnable::run,
                        new TakeScreenshotCallback() {
                            @Override
                            public void onSuccess(ScreenshotResult result) {
                                Bitmap hardware = Bitmap.wrapHardwareBuffer(
                                        result.getHardwareBuffer(), result.getColorSpace());
                                shot[0] = hardware == null ? null
                                        : hardware.copy(Bitmap.Config.ARGB_8888, false);
                                result.getHardwareBuffer().close();
                                done.countDown();
                            }

                            @Override
                            public void onFailure(int error) {
                                problem[0] = error;
                                done.countDown();
                            }
                        });
                await(done, 5000);
                if (shot[0] != null) {
                    return encode(shot[0]);
                }
                if (problem[0] != SCREENSHOT_TOO_SOON || tries > 2) {
                    throw new Refused(problem[0] == SCREENSHOT_SECURE
                            ? "This app does not allow pictures. Work with the list."
                            : "Android could not take a picture. Work with the list.");
                }
                SystemClock.sleep(400);
            }
        } finally {
            AssistantService.hide(this, false);
        }
    }

    private static String encode(Bitmap shot) {
        float scale = Math.min(1f, (float) PICTURE_SIDE / Math.max(shot.getWidth(), shot.getHeight()));
        Bitmap small = Bitmap.createScaledBitmap(shot, Math.round(shot.getWidth() * scale),
                Math.round(shot.getHeight() * scale), true);
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        small.compress(Bitmap.CompressFormat.JPEG, 70, out);
        return Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP);
    }

    /** For the list of private apps in the settings. */
    static JSONArray appsWithPrivacy(Context context) throws JSONException {
        Set<String> hidden = Choices.privateApps(context);
        JSONArray list = new JSONArray();
        for (Map.Entry<String, String> app : installedApps(context).entrySet()) {
            list.put(new JSONObject().put("name", app.getKey()).put("package", app.getValue())
                    .put("private", hidden.contains(app.getValue())));
        }
        return list;
    }
}
