package com.openfall.app;

import android.accessibilityservice.AccessibilityService;
import android.content.Context;
import android.content.pm.PackageManager;
import android.graphics.Point;
import android.graphics.Rect;
import android.hardware.display.DisplayManager;
import android.os.Build;
import android.text.TextUtils;
import android.view.Display;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * Turns the screen into a short numbered list: what can be read, and what can be used. A row
 * of a list becomes one line with all its words, so the AI has less to read.
 */
final class ScreenReader {
    static final int MAX_ELEMENTS = 150;
    private static final int MAX_LABEL = 300;
    private static final int MAX_DEPTH = 60;

    final List<AccessibilityNodeInfo> nodes = new ArrayList<>();
    private final List<String> labels = new ArrayList<>();  // What each of them says
    final Point size;
    String owner = "";  // The app in front
    boolean isPrivate;
    boolean isOurs;
    private final AccessibilityService service;
    private final JSONArray elements = new JSONArray();
    private boolean keyboard;
    private int more;

    ScreenReader(AccessibilityService service) {
        this.service = service;
        size = screenSize(service);
    }

    static Point screenSize(Context context) {
        Point size = new Point();
        context.getSystemService(DisplayManager.class).getDisplay(Display.DEFAULT_DISPLAY)
                .getRealSize(size);
        return size;
    }

    /** Reads what lies on top, down to the first window that covers the rest. */
    ScreenReader read() throws JSONException {
        Set<String> hidden = Choices.privateApps(service);
        List<AccessibilityNodeInfo> roots = new ArrayList<>();
        for (AccessibilityWindowInfo window : service.getWindows()) {
            if (window.getType() == AccessibilityWindowInfo.TYPE_INPUT_METHOD) {
                keyboard = true;
                continue;
            }
            Rect box = new Rect();
            window.getBoundsInScreen(box);
            boolean isApp = window.getType() == AccessibilityWindowInfo.TYPE_APPLICATION;
            boolean isLarge = (long) box.width() * box.height() > (long) size.x * size.y / 5;
            if (!isApp && !(window.getType() == AccessibilityWindowInfo.TYPE_SYSTEM && isLarge)) {
                continue;  // The status bar, a divider, or our own orb
            }
            AccessibilityNodeInfo root = window.getRoot();
            if (root == null) {
                continue;
            }
            String app = String.valueOf(root.getPackageName());
            boolean ours = app.equals(service.getPackageName());
            if (ours && !isApp) {
                continue;  // Our small window
            }
            if (owner.isEmpty()) {
                owner = app;
            }
            if (ours) {
                isOurs = true;
                break;
            }
            if (hidden.contains(app)) {
                isPrivate = true;
                break;
            }
            roots.add(root);
            if (box.height() > size.y * 0.8 && box.width() > size.x * 0.8) {
                break;
            }
        }
        if (!isPrivate && !isOurs) {  // Not even the window above it is told then
            for (AccessibilityNodeInfo root : roots) {
                walk(root, 0, false);
            }
        }
        return this;
    }

    JSONObject json() throws JSONException {
        String note = isPrivate ? "The user made this app private. You cannot see or use it. "
                + "Go home or open another app."
                : isOurs ? "This is OpenFall itself, which you cannot use. Open the app you "
                + "need." : "";
        return new JSONObject()
                .put("app", isPrivate ? "A private app" : appName(service, owner))
                .put("package", isPrivate ? "" : owner)
                .put("keyboard", keyboard)
                .put("size", new JSONArray().put(size.x).put(size.y))
                .put("elements", elements).put("more", more).put("note", note);
    }

    /** Such as while an app is still opening. */
    boolean isEmpty() {
        return elements.length() == 0 && !isPrivate && !isOurs;
    }

    /**
     * Where something of an earlier list is now, or null. An app uses the rows of a list again
     * for other content, so the same row may be another chat when a message has arrived.
     */
    AccessibilityNodeInfo find(ScreenReader earlier, int number, boolean sameWords) {
        if (number < 1 || number > earlier.nodes.size()) {
            return null;
        }
        String label = earlier.labels.get(number - 1);
        int place = nodes.indexOf(earlier.nodes.get(number - 1));
        if (place >= 0) {
            AccessibilityNodeInfo node = nodes.get(place);
            String now = labels.get(place);
            if (!sameWords || node.isEditable() || now.equals(label)
                    || !isInList(node) && withoutNumbers(now).equals(withoutNumbers(label))) {
                return node;  // Outside a list only a number has changed, such as a time
            }
        }
        place = labels.indexOf(label);
        boolean isOnlyOne = place >= 0 && place == labels.lastIndexOf(label);
        return isOnlyOne && !label.trim().isEmpty() ? nodes.get(place) : null;
    }

    private static String withoutNumbers(String label) {
        return label.replaceAll("\\p{Nd}+", "0");
    }

    private static boolean isInList(AccessibilityNodeInfo node) {
        for (AccessibilityNodeInfo part = node.getParent(); part != null; part = part.getParent()) {
            if (part.isScrollable() || part.getCollectionInfo() != null) {
                return true;
            }
        }
        return false;
    }

    /** Changes when something on the screen does. */
    String signature() {
        return owner + elements;
    }

    static String appName(Context context, String app) {
        PackageManager manager = context.getPackageManager();
        try {
            return manager.getApplicationLabel(manager.getApplicationInfo(app, 0)).toString();
        } catch (PackageManager.NameNotFoundException unknown) {
            return app;
        }
    }

    private static boolean isControl(AccessibilityNodeInfo node) {
        return node.isClickable() || node.isLongClickable() || node.isEditable()
                || node.isCheckable();
    }

    private void walk(AccessibilityNodeInfo node, int depth, boolean told) throws JSONException {
        if (node == null || depth > MAX_DEPTH || !node.isVisibleToUser()) {
            return;
        }
        Rect box = new Rect();
        node.getBoundsInScreen(box);
        boolean onScreen = box.intersect(0, 0, size.x, size.y) && !box.isEmpty();
        boolean control = isControl(node);
        String text = text(node);
        String about = about(node);
        if (onScreen && control) {
            if (!node.isEditable() && text.isEmpty()) {
                Set<String> words = new LinkedHashSet<>();
                collect(node, words, depth);
                words.remove(about);
                text = shorten(TextUtils.join(" · ", words));
            }
            add(node, text, about, box);
            told = true;
        } else if (onScreen && !told && !(text.isEmpty() && about.isEmpty())) {
            add(node, text, about, box);
        } else if (onScreen && node.isScrollable()) {
            add(node, "", about, box);
        }
        for (int i = 0; i < node.getChildCount(); i++) {
            walk(node.getChild(i), depth + 1, told);
        }
    }

    /** The words inside a control, without those of the controls inside it. */
    private void collect(AccessibilityNodeInfo node, Set<String> words, int depth) {
        for (int i = 0; i < node.getChildCount() && depth < MAX_DEPTH; i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child == null || !child.isVisibleToUser() || isControl(child)) {
                continue;
            }
            String text = text(child);
            text = text.isEmpty() ? about(child) : text;
            if (!text.isEmpty()) {
                words.add(text);
            }
            collect(child, words, depth + 1);
        }
    }

    private static String shorten(CharSequence text) {
        String clean = text == null ? "" : text.toString().trim();
        if (clean.length() <= MAX_LABEL) {
            return clean;
        }
        // An emoji is two characters, and half of one would make the whole answer unreadable
        boolean cutsEmoji = Character.isHighSurrogate(clean.charAt(MAX_LABEL - 1));
        return clean.substring(0, cutsEmoji ? MAX_LABEL - 1 : MAX_LABEL) + "…";
    }

    private static String text(AccessibilityNodeInfo node) {
        return node.isPassword() || node.isShowingHintText() ? "" : shorten(node.getText());
    }

    private static String about(AccessibilityNodeInfo node) {
        CharSequence about = node.getContentDescription();
        if (TextUtils.isEmpty(about)) {
            about = node.getHintText();
        }
        if (TextUtils.isEmpty(about) && node.isShowingHintText()) {
            about = node.getText();
        }
        return shorten(about);
    }

    private void add(AccessibilityNodeInfo node, String text, String about, Rect box)
            throws JSONException {
        if (nodes.size() >= MAX_ELEMENTS) {
            more++;
            return;
        }
        nodes.add(node);
        String name = node.getViewIdResourceName();
        labels.add(text + "\n" + about + "\n" + (name == null ? "" : name));
        JSONArray marks = new JSONArray();
        if (node.isPassword()) {
            marks.put("password");
        }
        if (node.isEditable() && node.isFocused()) {
            marks.put("has the cursor");
        }
        if (node.isCheckable()) {
            marks.put(node.isChecked() ? "on" : "off");
        }
        if (node.isSelected()) {
            marks.put("selected");
        }
        if (!node.isEnabled()) {
            marks.put("disabled");
        }
        if (node.isScrollable()) {
            marks.put("can scroll");
        }
        if (Build.VERSION.SDK_INT >= 30 && !TextUtils.isEmpty(node.getStateDescription())) {
            marks.put(shorten(node.getStateDescription()));
        }
        elements.put(new JSONObject()
                .put("n", nodes.size()).put("kind", kind(node)).put("text", text)
                .put("about", about.equals(text) ? "" : about)
                .put("name", name == null ? "" : name)
                .put("box", new JSONArray().put(box.left).put(box.top).put(box.right)
                        .put(box.bottom))
                .put("marks", marks));
    }

    private static String kind(AccessibilityNodeInfo node) {
        String type = String.valueOf(node.getClassName());
        type = type.substring(type.lastIndexOf('.') + 1);
        if (node.isEditable()) {
            return "field";
        }
        if (type.contains("SeekBar") || type.contains("Slider")) {
            return "slider";
        }
        if (node.isCheckable()) {
            return type.contains("CheckBox") ? "checkbox"
                    : type.contains("Radio") ? "choice" : "switch";
        }
        if (type.contains("Button")) {
            return "button";
        }
        if (node.isClickable() || node.isLongClickable()) {
            return type.contains("Image") ? "button" : "item";
        }
        return node.isScrollable() ? "list" : type.contains("Image") ? "image" : "text";
    }
}
