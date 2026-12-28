package com.openfall.app;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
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
import android.widget.TextView;
import android.widget.Toast;

import com.google.zxing.integration.android.IntentIntegrator;
import com.google.zxing.integration.android.IntentResult;

import java.util.Arrays;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Scans the QR code that OpenFall shows on the computer, then opens the page that the
 * computer serves through its temporary address. All the work happens on the computer.
 */
public class MainActivity extends Activity {
    private static final Pattern CODE =
            Pattern.compile("https://[a-z0-9-]+\\.trycloudflare\\.com/#[A-Za-z0-9_-]{20,100}");
    private static final String ADDRESS = "address";
    // The second form is for names with letters other than English ones
    private static final Pattern FILE_NAME =
            Pattern.compile("filename=\"([^\"]+)\"|filename\\*=utf-8''([^;]+)",
                    Pattern.CASE_INSENSITIVE);
    private static final int MICROPHONE = 1;
    private static final int FILES = 2;
    private static final int RETRIES = 6;
    private static final int RETRY_MS = 2500;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private SharedPreferences saved;
    private WebView web;
    private LinearLayout start;
    private TextView message;
    private Button scan;
    private Button retry;
    private String target = "";
    private int failures;
    private boolean failed;
    private boolean gaveUp;
    private PermissionRequest waitingForMicrophone;
    private ValueCallback<Uri[]> waitingForFiles;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        saved = getPreferences(MODE_PRIVATE);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.background));
        web = createWeb();
        start = createStart();
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));
        root.addView(start, new FrameLayout.LayoutParams(-1, -1));
        keepClearOfSystemBars(root);
        setContentView(root);

        String address = saved.getString(ADDRESS, "");
        if (address.isEmpty()) {
            showStart("On your computer, open OpenFall, choose Phone & remote, then "
                    + "scan the QR code.", false);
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
        settings.setUserAgentString(settings.getUserAgentString() + " OpenFallPhone/1.0");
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

        scan = new Button(this);
        scan.setText("Scan the QR code");
        scan.setAllCaps(false);
        scan.setTextSize(17);
        scan.setTextColor(0xFF0D1730);
        scan.setBackgroundTintList(ColorStateList.valueOf(getColor(R.color.accent)));
        scan.setOnClickListener(view -> scan());
        box.addView(scan, wrap(24));

        retry = new Button(this, null, android.R.attr.borderlessButtonStyle);
        retry.setText("Try again");
        retry.setAllCaps(false);
        retry.setTextSize(16);
        retry.setOnClickListener(view -> open(saved.getString(ADDRESS, "")));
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

    private void showStart(String text, boolean canRetry) {
        message.setText(text);
        scan.setVisibility(View.VISIBLE);
        retry.setVisibility(canRetry ? View.VISIBLE : View.GONE);
        start.setVisibility(View.VISIBLE);
    }

    // Connection

    private void scan() {
        handler.removeCallbacksAndMessages(null);
        new IntentIntegrator(this)
                .setDesiredBarcodeFormats(IntentIntegrator.QR_CODE)
                .setPrompt("Point at the QR code on your computer")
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
        IntentResult code = IntentIntegrator.parseActivityResult(request, result, data);
        if (code == null) {
            super.onActivityResult(request, result, data);
        } else if (code.getContents() != null) {
            if (CODE.matcher(code.getContents()).matches()) {
                open(code.getContents());
            } else {
                showStart("That is not an OpenFall QR code. On your computer, open "
                        + "OpenFall and choose Phone & remote.", false);
            }
        } else if (start.getVisibility() == View.VISIBLE && !target.isEmpty()) {
            open(target);  // Nothing was scanned, so go on trying
        }
    }

    private void open(String address) {
        failures = 0;
        gaveUp = false;
        target = address;
        // An address from before stops working when OpenFall is started again
        boolean isNew = address.contains("#");
        message.setText(isNew ? "Connecting to your computer…"
                : "Connecting to your computer…\n\nWas OpenFall restarted there? Then choose "
                        + "Phone & remote on it and scan the new QR code.");
        scan.setVisibility(isNew ? View.GONE : View.VISIBLE);
        retry.setVisibility(View.GONE);
        start.setVisibility(View.VISIBLE);
        load();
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
        failed = true;
        start.setVisibility(View.VISIBLE);
        failures++;
        if (failures < RETRIES) {
            handler.postDelayed(this::load, RETRY_MS);
        } else {
            gaveUp = true;
            showStart("Your computer did not answer. Check that it is on and OpenFall is "
                    + "running. If OpenFall was restarted, scan its new QR code.", true);
        }
    }

    private static String origin(Uri uri) {
        return uri.getScheme() + "://" + uri.getHost() + "/";
    }

    private boolean isComputer(Uri uri) {
        return !target.isEmpty() && origin(uri).equals(origin(Uri.parse(target)));
    }

    private class Pages extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if (isComputer(uri)) {
                return false;
            }
            if ("openfall".equals(uri.getScheme())) {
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
            // The code after # works only once. The page keeps its own access from here.
            target = origin(Uri.parse(url));
            saved.edit().putString(ADDRESS, target).apply();
            view.clearHistory();
            start.setVisibility(View.GONE);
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
        Toast.makeText(this, "Saving " + name, Toast.LENGTH_SHORT).show();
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
    public void onRequestPermissionsResult(int code, String[] names, int[] results) {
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

    // Life cycle

    @Override
    protected void onResume() {
        super.onResume();
        if (gaveUp) {
            open(saved.getString(ADDRESS, ""));  // The computer may be reachable again
        }
    }

    @Override
    public void onBackPressed() {
        moveTaskToBack(true);  // Keep the connection, like other chat apps
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        web.destroy();
        super.onDestroy();
    }
}
