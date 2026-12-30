package com.openfall.app;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import com.google.zxing.integration.android.IntentIntegrator;
import com.google.zxing.integration.android.IntentResult;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Scans the QR code that OpenFall shows on the computer, then opens the page that the
 * computer serves through its temporary address. All the work happens on the computer. When
 * the address has changed, the page finds the new one and asks for it to be opened.
 */
public class MainActivity extends Activity implements Bridge.Host {
    // The second form is for names with letters other than English ones
    private static final Pattern FILE_NAME =
            Pattern.compile("filename=\"([^\"]+)\"|filename\\*=utf-8''([^;]+)",
                    Pattern.CASE_INSENSITIVE);
    private static final int MICROPHONE = 1;
    private static final int FILES = 2;
    private static final int ASSISTANT = 3;
    private static final int OVERLAY = 4;
    static boolean isOpen;  // On the screen now
    private static final int RETRY_MS = 2500;
    private static final int RETRY_LATER_MS = 10_000;
    private static final int LOST_MS = 60_000;  // As in web/phone.js

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WebView web;
    private Bridge bridge;
    private LinearLayout start;
    private TextView message;
    private ProgressBar busy;
    private Button scan;
    private Button retry;
    private String target = "";
    private boolean failed;
    private boolean lost;  // No answer for so long that scanning is offered, too
    private long leftAt;
    private String shared = "";  // Text from the share menu of another app
    private PermissionRequest waitingForMicrophone;
    private ValueCallback<Uri[]> waitingForFiles;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.background));
        web = createWeb();
        bridge = new Bridge(this, web, this);
        start = createStart();
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));
        root.addView(start, new FrameLayout.LayoutParams(-1, -1));
        keepClearOfSystemBars(root);
        setContentView(root);

        takeShared(getIntent());
        String address = Choices.address(this);
        if (address.isEmpty()) {
            showStart(R.string.start, false);
        } else {
            open(address);
        }
    }

    // Views

    private WebView createWeb() {
        WebView view = new WebView(this);
        view.setBackgroundColor(getColor(R.color.background));
        WebSettings settings = view.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setUserAgentString(settings.getUserAgentString() + " OpenFallPhone/1.2");
        view.setWebViewClient(new Pages());
        view.setWebChromeClient(new Questions());
        view.setDownloadListener((url, agent, disposition, type, length) ->
                save(Uri.parse(url), disposition));
        return view;
    }

    private LinearLayout createStart() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(getColor(R.color.background));
        int space = dp(24);
        box.setPadding(space, space, space, space);

        TextView title = new TextView(this);
        title.setText("OpenFall");
        title.setTextSize(30);
        title.setTextColor(Color.WHITE);
        box.addView(title, wrap(0));

        message = new TextView(this);
        message.setTextSize(16);
        message.setGravity(Gravity.CENTER);
        message.setTextColor(0xFFA5ADBD);
        message.setMaxWidth(dp(320));
        box.addView(message, wrap(12));

        busy = new ProgressBar(this);
        busy.setIndeterminateTintList(ColorStateList.valueOf(getColor(R.color.accent)));
        box.addView(busy, wrap(24));

        scan = new Button(this);
        scan.setText(R.string.scan);
        scan.setAllCaps(false);
        scan.setTextSize(17);
        scan.setTextColor(0xFF0D1730);
        scan.setBackgroundTintList(ColorStateList.valueOf(getColor(R.color.accent)));
        scan.setOnClickListener(view -> scan());
        box.addView(scan, wrap(24));

        retry = new Button(this, null, android.R.attr.borderlessButtonStyle);
        retry.setText(R.string.retry);
        retry.setAllCaps(false);
        retry.setTextSize(16);
        retry.setOnClickListener(view -> open(Choices.address(this)));
        box.addView(retry, wrap(8));
        return box;
    }

    private LinearLayout.LayoutParams wrap(int top) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-2, -2);
        params.topMargin = dp(top);
        return params;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void keepClearOfSystemBars(ViewGroup root) {
        if (Build.VERSION.SDK_INT < 30) {
            return;  // Older versions already keep the bars and keyboard outside
        }
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return WindowInsets.CONSUMED;
        });
    }

    private void showConnecting() {
        message.setText(R.string.connecting);
        busy.setVisibility(View.VISIBLE);
        scan.setVisibility(View.GONE);
        retry.setVisibility(View.GONE);
        start.setVisibility(View.VISIBLE);
    }

    private void showStart(int text, boolean canRetry) {
        message.setText(text);
        busy.setVisibility(View.GONE);
        scan.setVisibility(View.VISIBLE);
        retry.setVisibility(canRetry ? View.VISIBLE : View.GONE);
        start.setVisibility(View.VISIBLE);
    }

    // Connection

    private void scan() {
        handler.removeCallbacksAndMessages(null);
        new IntentIntegrator(this)
                .setDesiredBarcodeFormats(IntentIntegrator.QR_CODE)
                .setPrompt(getString(R.string.point))
                .setBeepEnabled(false)
                .setOrientationLocked(false)
                .initiateScan();
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == FILES) {
            filesChosen(result == RESULT_OK ? data : null);
            return;
        }
        if (request == OVERLAY) {
            Choices.set(this, Choices.ASSISTANT, Settings.canDrawOverlays(this));
            AssistantService.turnOn(this);
            return;
        }
        IntentResult code = IntentIntegrator.parseActivityResult(request, result, data);
        if (code == null) {
            super.onActivityResult(request, result, data);
        } else if (code.getContents() != null) {
            if (Choices.CODE.matcher(code.getContents()).matches()) {
                open(code.getContents());
            } else {
                showStart(R.string.other_code, !Choices.address(this).isEmpty());
            }
        } else if (start.getVisibility() == View.VISIBLE && !target.isEmpty()) {
            open(target);  // Nothing was scanned, so go on trying
            offerScan();
        }
    }

    /** This phone is paired, so at first it only waits. Scanning is offered much later. */
    private void open(String address) {
        handler.removeCallbacksAndMessages(null);
        lost = false;
        target = address;
        showConnecting();
        handler.postDelayed(this::offerScan, LOST_MS);
        load();
    }

    private void offerScan() {
        lost = true;
        showStart(R.string.no_answer, true);
    }

    private void load() {
        failed = false;
        // A different page first, because a change after # alone would not load anything.
        web.loadUrl("about:blank");
        web.loadUrl(target);
    }

    private void loadFailed() {
        if (failed) {
            return;
        }
        if (start.getVisibility() != View.VISIBLE) {
            open(target);  // A page that was there before
            return;
        }
        failed = true;
        String saved = Choices.address(this);
        if (lost && target.contains("#") && !saved.isEmpty()) {
            target = saved;  // The code has ended, but the page from before can find the way
        }
        if (isOpen) {  // Otherwise it goes on in onResume
            handler.postDelayed(this::load, lost ? RETRY_LATER_MS : RETRY_MS);
        }
    }

    private boolean isComputer(Uri uri) {
        return Choices.isSame(target, uri);
    }

    private class Pages extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (isComputer(uri)) {
                return false;
            }
            if (request.isForMainFrame() && Choices.CODE.matcher(uri.toString()).matches()) {
                open(uri.toString());  // The computer's new address, with a code for this phone
            } else if ("openfall".equals(uri.getScheme())) {
                scan();
            } else if ("https".equals(uri.getScheme()) && request.hasGesture()) {
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (ActivityNotFoundException ignored) {
                    // No browser is installed
                }
            }
            return true;
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request,
                                    WebResourceError error) {
            if (request.isForMainFrame()) {
                loadFailed();
            }
        }

        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request,
                                        WebResourceResponse response) {
            if (request.isForMainFrame()) {
                loadFailed();
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (failed || !isComputer(Uri.parse(url))) {
                return;
            }
            handler.removeCallbacksAndMessages(null);
            lost = false;
            // The code after # works only once. The page keeps its own access from here.
            target = Choices.origin(Uri.parse(url));
            Choices.setAddress(MainActivity.this, target);
            view.clearHistory();
            start.setVisibility(View.GONE);
            passShared();
        }
    }

    // Files

    private void filesChosen(Intent data) {
        if (waitingForFiles == null) {
            return;
        }
        Uri[] files = null;
        if (data != null && data.getClipData() != null) {
            ClipData several = data.getClipData();
            files = new Uri[several.getItemCount()];
            for (int i = 0; i < files.length; i++) {
                files[i] = several.getItemAt(i).getUri();
            }
        } else if (data != null && data.getData() != null) {
            files = new Uri[] {data.getData()};
        }
        waitingForFiles.onReceiveValue(files);
        waitingForFiles = null;
    }

    private void save(Uri file, String disposition) {
        if (!isComputer(file)) {
            return;
        }
        String name = "OpenFall file";
        Matcher found = FILE_NAME.matcher(disposition == null ? "" : disposition);
        if (found.find()) {
            name = found.group(1) != null ? found.group(1) : Uri.decode(found.group(2));
        }
        name = name.replaceAll("[/\\\\]", "_");
        DownloadManager.Request request = new DownloadManager.Request(file)
                .setTitle(name)
                .setNotificationVisibility(
                        DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
        if (Build.VERSION.SDK_INT >= 29) {
            request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
        } else {  // Older versions need a permission for the shared folder
            request.setDestinationInExternalFilesDir(
                    this, Environment.DIRECTORY_DOWNLOADS, name);
        }
        getSystemService(DownloadManager.class).enqueue(request);
        Toast.makeText(this, getString(R.string.saving, name), Toast.LENGTH_SHORT).show();
    }

    // What the page asks for: the microphone and files

    private class Questions extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> answer,
                                         FileChooserParams params) {
            filesChosen(null);  // An earlier question that was never answered
            waitingForFiles = answer;
            Intent choose = params.createIntent();
            choose.putExtra(Intent.EXTRA_ALLOW_MULTIPLE,
                    params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
            try {
                startActivityForResult(choose, FILES);
            } catch (ActivityNotFoundException noFileApp) {
                waitingForFiles = null;
                return false;
            }
            return true;
        }

        @Override
        public void onPermissionRequest(PermissionRequest request) {
            boolean onlySound = Arrays.equals(request.getResources(),
                    new String[] {PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            if (!onlySound || !isComputer(request.getOrigin())) {
                request.deny();
            } else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                    == PackageManager.PERMISSION_GRANTED) {
                request.grant(request.getResources());
            } else {
                waitingForMicrophone = request;
                requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, MICROPHONE);
            }
        }
    }

    @Override
    public void askPermissions() {
        List<String> missing = new ArrayList<>();
        if (!Speech.mayListen(this)) {
            missing.add(Manifest.permission.RECORD_AUDIO);
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            missing.add(Manifest.permission.POST_NOTIFICATIONS);
        }
        if (missing.isEmpty()) {
            startAssistant();
        } else {
            requestPermissions(missing.toArray(new String[0]), ASSISTANT);
        }
    }

    private void startAssistant() {
        if (!Choices.isOn(this, Choices.ASSISTANT)) {
            return;
        }
        if (Settings.canDrawOverlays(this)) {
            AssistantService.turnOn(this);
            return;
        }
        Toast.makeText(this, R.string.overlay, Toast.LENGTH_LONG).show();
        startActivityForResult(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:" + getPackageName())), OVERLAY);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] names, int[] results) {
        if (code == ASSISTANT) {
            startAssistant();  // Typing works without the microphone
            return;
        }
        if (code != MICROPHONE || waitingForMicrophone == null) {
            return;
        }
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
            waitingForMicrophone.grant(waitingForMicrophone.getResources());
        } else {
            waitingForMicrophone.deny();
        }
        waitingForMicrophone = null;
    }

    // From the share menu of another app

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        takeShared(intent);
        if (start.getVisibility() != View.VISIBLE) {
            passShared();
        }
    }

    private void takeShared(Intent intent) {
        String text = Intent.ACTION_SEND.equals(intent.getAction())
                ? intent.getStringExtra(Intent.EXTRA_TEXT) : null;
        if (text != null) {
            shared = text;
            intent.removeExtra(Intent.EXTRA_TEXT);
        }
    }

    private void passShared() {
        if (!shared.isEmpty()) {
            bridge.tell(Bridge.event("shared", "text", shared));
            shared = "";
        }
    }

    // Life cycle

    @Override
    protected void onPause() {
        isOpen = false;
        leftAt = SystemClock.elapsedRealtime();
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        isOpen = true;
        if (start.getVisibility() == View.VISIBLE && !target.isEmpty() && (failed || lost)) {
            goOnTrying();
        } else if (!target.contains("#") && !Choices.address(this).equals(target)) {
            open(Choices.address(this));  // The small window has found the new address
        }
        if (Choices.isOn(this, Choices.ASSISTANT)) {
            AssistantService.turnOn(this);
        }
    }

    private void goOnTrying() {
        boolean isShort = SystemClock.elapsedRealtime() - leftAt < LOST_MS;
        if (!lost || !isShort) {
            // The computer may be reachable again. A code does not last that long.
            String saved = Choices.address(this);
            open(isShort || saved.isEmpty() ? target : saved);
        } else if (failed) {
            handler.removeCallbacksAndMessages(null);
            load();
        }
    }

    @Override
    public void onBackPressed() {
        moveTaskToBack(true);  // Keep the connection, like other chat apps
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        bridge.release();
        web.destroy();
        super.onDestroy();
    }
}
