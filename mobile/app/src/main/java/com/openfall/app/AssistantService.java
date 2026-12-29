package com.openfall.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.content.res.Configuration;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.Point;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.provider.Settings;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewConfiguration;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import androidx.core.app.ServiceCompat;

import java.util.Arrays;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * The orb above other apps, and the small window behind it. The window shows the same page of
 * the computer as the app does, so all chats and all rules are the same. Only the main thread
 * touches what is in here.
 */
public class AssistantService extends Service {
    private static final String OPEN = "open";
    private static final String STOP = "stop";
    private static final String OFF = "off";
    private static final String CHANNEL = "assistant";
    private static final int NOTICE = 1;
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private static AssistantService instance;

    private WindowManager windows;
    private LinearLayout bubble;
    private WindowManager.LayoutParams bubblePlace;
    private OrbView orb;
    private boolean atRight = true;
    private TextView step;
    private View stop;
    private FrameLayout popup;
    private WindowManager.LayoutParams popupPlace;
    private TextView trouble;
    private WebView web;
    private Bridge bridge;
    private WakeWord wake;
    private boolean pageReady;
    private String loaded = "";  // The address of the page in the window
    private boolean listenWhenReady;
    private boolean microphoneUsed;
    private String state = "idle";

    // For the rest of the app

    static boolean isOn() {
        return instance != null;
    }

    /** Only while the app is on the screen. Android gives no microphone otherwise. */
    static void turnOn(Context context) {
        if (Settings.canDrawOverlays(context)) {
            context.startForegroundService(new Intent(context, AssistantService.class));
        }
    }

    static void turnOff(Context context) {
        Choices.set(context, Choices.ASSISTANT, false);
        if (instance != null) {
            instance.stopSelf();
        }
    }

    static void update() {
        if (instance != null) {
            instance.updateWakeWord();
        }
    }

    /** The page has an answer or a question. The app itself shows that too. */
    static void openPopup() {
        if (instance != null && !MainActivity.isOpen) {
            instance.showPopup(true);
        }
    }

    static void openAndListen() {
        if (instance != null) {
            instance.woken();
        }
    }

    static void closePopup() {
        if (instance != null) {
            instance.showPopup(false);
        }
    }

    static void show(String state, String text) {
        if (instance != null) {
            instance.showState(state, text);
        }
    }

    static void level(float value) {
        if (instance != null) {
            instance.orb.setLevel(value);
        }
    }

    static void useMicrophone(boolean on) {
        if (instance != null) {
            instance.microphoneUsed = on;
            instance.updateWakeWord();
        }
    }

    // For ControlService, whose own thread waits until it is done

    private static void onMain(Runnable work) {
        CountDownLatch done = new CountDownLatch(1);
        MAIN.post(() -> {
            try {
                if (instance != null) {
                    work.run();
                }
            } finally {
                done.countDown();
            }
        });
        try {
            done.await(2, TimeUnit.SECONDS);
        } catch (InterruptedException stopped) {
            Thread.currentThread().interrupt();
        }
    }

    /** The small window goes away while the phone is used. */
    static void makeRoom(Context context) {
        onMain(() -> instance.showPopup(false));
    }

    static void hide(Context context, boolean on) {
        onMain(() -> {
            int visibility = on ? View.INVISIBLE : View.VISIBLE;
            instance.bubble.setVisibility(visibility);
            if (instance.isPopupOpen()) {
                instance.popup.setAlpha(on ? 0 : 1);
            }
        });
    }

    static void letTouchesThrough(Context context, boolean on) {
        onMain(() -> {
            int flag = WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE;
            instance.bubblePlace.flags = on ? instance.bubblePlace.flags | flag
                    : instance.bubblePlace.flags & ~flag;
            instance.windows.updateViewLayout(instance.bubble, instance.bubblePlace);
        });
    }

    // Life cycle

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int id) {
        String action = intent == null ? "" : String.valueOf(intent.getAction());
        if (instance == null || intent == null || intent.getAction() == null) {
            comeForward();
        }
        if (!Settings.canDrawOverlays(this) || action.equals(OFF)) {
            Choices.set(this, Choices.ASSISTANT, false);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (instance == null) {
            instance = this;
            windows = getSystemService(WindowManager.class);
            wake = new WakeWord(this, this::woken);
            createBubble();
            createPopup();
            Bridge.tellAbout(this);
        }
        updateWakeWord();
        if (action.equals(OPEN)) {
            showPopup(true);
        } else if (action.equals(STOP)) {
            stopTask();
        }
        return START_NOT_STICKY;
    }

    /** From here Android keeps it running, and gives it the microphone. */
    private void comeForward() {
        int type = Build.VERSION.SDK_INT >= 34
                ? ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE : 0;
        int sound = Build.VERSION.SDK_INT >= 30 && Speech.mayListen(this)
                ? ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE : 0;
        try {
            ServiceCompat.startForeground(this, NOTICE, notification(), type | sound);
        } catch (SecurityException notOnScreen) {  // Then there is no microphone
            ServiceCompat.startForeground(this, NOTICE, notification(), type);
        }
    }

    @Override
    public void onDestroy() {
        if (instance == this) {
            instance = null;
            wake.close();
            bridge.release();
            windows.removeView(bubble);
            windows.removeView(popup);
            web.destroy();
            Bridge.tellAbout(this);
        }
        super.onDestroy();
    }

    private PendingIntent action(String name) {
        Intent intent = new Intent(this, AssistantService.class).setAction(name);
        return PendingIntent.getService(this, name.hashCode(), intent,
                PendingIntent.FLAG_IMMUTABLE);
    }

    private Notification notification() {
        NotificationManager manager = getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL,
                getString(R.string.channel), NotificationManager.IMPORTANCE_LOW));
        return new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.orb)
                .setContentTitle(getString(isWorking() ? R.string.working : R.string.ready))
                .setContentText(getString(isWorking() ? R.string.working_hint
                        : Choices.isOn(this, Choices.WAKE) ? R.string.wake_hint
                        : R.string.ready_hint))
                .setContentIntent(action(OPEN))
                .addAction(button(R.string.stop_task, STOP))
                .addAction(button(R.string.turn_off, OFF))
                .setOngoing(true)
                .build();
    }

    private Notification.Action button(int text, String name) {
        return new Notification.Action.Builder(null, getString(text), action(name)).build();
    }

    // The orb

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private static GradientDrawable shape(int color, float radius) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(radius);
        return shape;
    }

    private void createBubble() {
        orb = new OrbView(this);
        step = new TextView(this);
        step.setTextColor(Color.WHITE);
        step.setTextSize(13);
        step.setMaxLines(1);
        step.setEllipsize(TextUtils.TruncateAt.END);
        step.setMaxWidth(dp(190));
        step.setPadding(dp(4), 0, dp(4), 0);
        TextView cross = new TextView(this);
        cross.setText(R.string.stop);
        cross.setTextSize(13);
        cross.setTextColor(0xFF2B0D07);
        cross.setGravity(Gravity.CENTER);
        cross.setPadding(dp(14), 0, dp(14), 0);
        cross.setMinHeight(dp(36));
        cross.setBackground(shape(0xFFFF8D78, dp(18)));
        cross.setContentDescription(getString(R.string.stop_task));
        cross.setOnClickListener(view -> stopTask());
        stop = cross;

        bubble = new LinearLayout(this);
        bubble.setGravity(Gravity.CENTER_VERTICAL);
        bubble.addView(orb, new LinearLayout.LayoutParams(dp(60), dp(60)));
        bubble.addView(step, new LinearLayout.LayoutParams(-2, -2));
        LinearLayout.LayoutParams right = new LinearLayout.LayoutParams(-2, dp(36));
        right.rightMargin = dp(10);
        bubble.addView(stop, right);
        orb.setOnTouchListener(new Drag());

        bubblePlace = new WindowManager.LayoutParams(-2, -2,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                        | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
                PixelFormat.TRANSLUCENT);
        bubblePlace.gravity = Gravity.TOP | Gravity.START;
        Point size = ScreenReader.screenSize(this);
        bubblePlace.y = Math.round(size.y * 0.62f);
        windows.addView(bubble, bubblePlace);
        showState("idle", "");
    }

    /** A tap opens the window, and a finger that moves takes the orb along. */
    private final class Drag implements View.OnTouchListener {
        private float x;
        private float y;
        private int fromX;
        private int fromY;
        private boolean moved;

        @Override
        public boolean onTouch(View view, MotionEvent event) {
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    x = event.getRawX();
                    y = event.getRawY();
                    fromX = bubblePlace.x;
                    fromY = bubblePlace.y;
                    moved = false;
                    return true;
                case MotionEvent.ACTION_MOVE:
                    int slop = ViewConfiguration.get(AssistantService.this).getScaledTouchSlop();
                    moved |= Math.hypot(event.getRawX() - x, event.getRawY() - y) > slop;
                    if (moved) {
                        bubblePlace.x = fromX + Math.round(event.getRawX() - x);
                        bubblePlace.y = fromY + Math.round(event.getRawY() - y);
                        windows.updateViewLayout(bubble, bubblePlace);
                    }
                    return true;
                case MotionEvent.ACTION_UP:
                    if (moved) {
                        atRight = bubblePlace.x + bubble.getWidth() / 2
                                > ScreenReader.screenSize(AssistantService.this).x / 2;
                        moveToSide();
                    } else {
                        view.performClick();
                        showPopup(true);
                        listenWhenReady = state.equals("idle");
                        listenIfReady();
                    }
                    return true;
                default:
                    return false;
            }
        }
    }

    private void moveToSide() {
        Point size = ScreenReader.screenSize(this);
        bubble.measure(0, 0);
        bubblePlace.x = atRight ? Math.max(0, size.x - bubble.getMeasuredWidth() - dp(2)) : dp(2);
        bubblePlace.y = Math.max(dp(30), Math.min(bubblePlace.y, size.y - dp(120)));
        windows.updateViewLayout(bubble, bubblePlace);
    }

    private boolean isWorking() {
        return state.equals("working") || state.equals("asking");
    }

    private void showState(String next, String text) {
        boolean before = isWorking();
        state = next;
        boolean working = isWorking();
        if (working != before) {
            getSystemService(NotificationManager.class).notify(NOTICE, notification());
        }
        orb.setState(next);
        orb.setContentDescription(working ? "OpenFall: " + text
                : getString(R.string.assistant));
        step.setText(next.equals("asking") ? getString(R.string.asking) : text);
        step.setVisibility(working ? View.VISIBLE : View.GONE);
        stop.setVisibility(working ? View.VISIBLE : View.GONE);
        bubble.setBackground(working ? shape(0xF01A1F29, dp(30)) : null);
        moveToSide();
        updateWakeWord();
    }

    private void stopTask() {
        ControlService.halt();  // At once, also when the computer cannot be reached
        bridge.stopListening();
        bridge.tell(Bridge.event("stop"));
    }

    @Override
    public void onConfigurationChanged(Configuration configuration) {
        super.onConfigurationChanged(configuration);
        if (instance == this) {
            moveToSide();
            popupPlace.height = popupHeight();
            windows.updateViewLayout(popup, popupPlace);
        }
    }

    // The small window

    private int popupHeight() {
        return Math.round(ScreenReader.screenSize(this).y * 0.58f);
    }

    private void createPopup() {
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.background));
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setUserAgentString(settings.getUserAgentString() + " OpenFallPhone/1.2");
        web.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false);
        web.setWebViewClient(new Pages());
        web.setWebChromeClient(new Questions());
        bridge = new Bridge(this, web, null);

        trouble = new TextView(this);
        trouble.setGravity(Gravity.CENTER);
        trouble.setTextSize(16);
        trouble.setTextColor(0xFFA5ADBD);
        trouble.setPadding(dp(32), dp(32), dp(32), dp(32));
        trouble.setBackgroundColor(getColor(R.color.background));

        popup = new FrameLayout(this) {
            @Override
            public boolean dispatchKeyEvent(KeyEvent event) {
                if (event.getKeyCode() == KeyEvent.KEYCODE_BACK) {
                    if (event.getAction() == KeyEvent.ACTION_UP) {
                        showPopup(false);
                    }
                    return true;
                }
                return super.dispatchKeyEvent(event);
            }

            @Override
            public boolean dispatchTouchEvent(MotionEvent event) {
                if (event.getActionMasked() == MotionEvent.ACTION_OUTSIDE) {
                    showPopup(false);
                    return true;
                }
                return super.dispatchTouchEvent(event);
            }
        };
        popup.setBackground(shape(getColor(R.color.background), dp(26)));
        popup.setClipToOutline(true);
        popup.addView(web, new FrameLayout.LayoutParams(-1, -1));
        popup.addView(trouble, new FrameLayout.LayoutParams(-1, -1));
        popupPlace = new WindowManager.LayoutParams(-1, popupHeight(),
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL
                        | WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH
                        | WindowManager.LayoutParams.FLAG_HARDWARE_ACCELERATED,
                PixelFormat.TRANSLUCENT);
        popupPlace.gravity = Gravity.BOTTOM;
        popupPlace.softInputMode = WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE;
        popupPlace.windowAnimations = android.R.style.Animation_InputMethod;
        if (Build.VERSION.SDK_INT >= 30) {  // It moves up when the keyboard opens
            popupPlace.setFitInsetsTypes(WindowInsets.Type.systemBars() | WindowInsets.Type.ime());
        }
        popup.setVisibility(View.GONE);
        windows.addView(popup, popupPlace);
        load();
    }

    private void load() {
        pageReady = false;
        String address = Choices.address(this);
        loaded = address;
        trouble.setVisibility(View.VISIBLE);
        if (address.isEmpty()) {
            trouble.setText(R.string.connect_first);
        } else {
            trouble.setText(R.string.connecting);
            web.loadUrl(address);
        }
    }

    private boolean isPopupOpen() {
        return popup.getVisibility() == View.VISIBLE;
    }

    private void showPopup(boolean on) {
        if (on == isPopupOpen()) {
            return;
        }
        if (on && (!pageReady || !loaded.equals(Choices.address(this)))) {
            load();
        }
        if (!on) {
            listenWhenReady = false;
            bridge.stopListening();
        }
        popup.setVisibility(on ? View.VISIBLE : View.GONE);
        orb.setVisibility(on ? View.GONE : View.VISIBLE);
        moveToSide();  // Its width was unknown while it was hidden
        if (on) {
            popup.requestFocus();
            web.requestFocus();
        }
        updateWakeWord();
    }

    private void woken() {
        showPopup(true);
        listenWhenReady = true;
        listenIfReady();
    }

    private void listenIfReady() {
        if (pageReady && listenWhenReady && isPopupOpen()) {
            listenWhenReady = false;
            bridge.tell(Bridge.event("wake"));
        }
    }

    private void updateWakeWord() {
        boolean free = !microphoneUsed && !state.equals("speaking") && !state.equals("listening");
        if (free && Choices.isOn(this, Choices.WAKE) && Speech.mayListen(this)) {
            wake.start();
        } else {
            wake.stop();
        }
    }

    private void openOutside(Intent intent) {
        try {
            startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            showPopup(false);
        } catch (ActivityNotFoundException ignored) {
            // No browser is installed
        }
    }

    private final class Pages extends WebViewClient {
        private boolean failed;

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (Choices.isSame(Choices.address(AssistantService.this), uri)) {
                return false;
            }
            if (request.isForMainFrame() && Choices.CODE.matcher(uri.toString()).matches()) {
                // The computer's new address, with a code for this phone
                Choices.setAddress(AssistantService.this, Choices.origin(uri));
                loaded = Choices.origin(uri);
                web.loadUrl(uri.toString());
            } else if ("openfall".equals(uri.getScheme())) {
                openOutside(new Intent(AssistantService.this, MainActivity.class));
            } else if ("https".equals(uri.getScheme()) && request.hasGesture()) {
                openOutside(new Intent(Intent.ACTION_VIEW, uri));
            }
            return true;
        }

        @Override
        public void onPageStarted(WebView view, String url, Bitmap icon) {
            failed = false;
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request,
                                    WebResourceError error) {
            if (request.isForMainFrame()) {
                failed = true;
                pageReady = false;
                trouble.setText(R.string.no_answer_popup);
                trouble.setVisibility(View.VISIBLE);
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (!failed && Choices.isSame(Choices.address(AssistantService.this), Uri.parse(url))) {
                pageReady = true;
                trouble.setVisibility(View.GONE);
                listenIfReady();
            }
        }
    }

    private final class Questions extends WebChromeClient {
        @Override
        public void onPermissionRequest(PermissionRequest request) {
            boolean onlySound = Arrays.equals(request.getResources(),
                    new String[] {PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            if (onlySound && Speech.mayListen(AssistantService.this) && Choices.isSame(
                    Choices.address(AssistantService.this), request.getOrigin())) {
                request.grant(request.getResources());
            } else {
                request.deny();
            }
        }
    }
}