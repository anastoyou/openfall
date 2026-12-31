package com.openfall.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;

import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/** What the user chose on this phone, and where the computer is. */
final class Choices {
    // From the QR code, or from the page, which adds what the user chose, such as &speak=yes
    static final Pattern CODE =
            Pattern.compile("https://[a-z0-9-]+\\.(?:trycloudflare\\.com|[a-z0-9-]+\\.ts\\.net)"
                    + "/#[A-Za-z0-9_-]{20,100}"
                    + "(?:&[a-z]{1,20}=[A-Za-z0-9_-]{1,20}){0,9}");
    static final String ASSISTANT = "assistant";
    static final String WAKE = "wake";
    static final String PICTURES = "pictures";
    private static final String ADDRESS = "address";
    private static final String PRIVATE = "private";
    // Nobody wants an AI in these, so they are private until the user says otherwise.
    private static final List<String> SECRETS = Arrays.asList(
            "com.google.android.apps.authenticator2", "com.azure.authenticator",
            "com.authy.authy", "com.x8bit.bitwarden", "com.agilebits.onepassword",
            "com.onepassword.android", "com.lastpass.lpandroid", "com.dashlane",
            "com.samsung.android.samsungpass", "keepass2android.keepass2android",
            "com.kunzisoft.keepass.free");

    private Choices() {}

    private static SharedPreferences saved(Context context) {
        return context.getSharedPreferences("MainActivity", Context.MODE_PRIVATE);
    }

    static boolean isOn(Context context, String name) {
        return saved(context).getBoolean(name, PICTURES.equals(name));
    }

    static void set(Context context, String name, boolean on) {
        saved(context).edit().putBoolean(name, on).apply();
    }

    static String address(Context context) {
        return saved(context).getString(ADDRESS, "");
    }

    static void setAddress(Context context, String address) {
        saved(context).edit().putString(ADDRESS, address).apply();
    }

    static Set<String> privateApps(Context context) {
        return new HashSet<>(saved(context).getStringSet(PRIVATE, new HashSet<>(SECRETS)));
    }

    static void setPrivate(Context context, String app, boolean on) {
        Set<String> apps = privateApps(context);
        if (on) {
            apps.add(app);
        } else {
            apps.remove(app);
        }
        saved(context).edit().putStringSet(PRIVATE, apps).apply();
    }

    static String origin(Uri uri) {
        return uri.getScheme() + "://" + uri.getHost() + "/";
    }

    /** Whether a page comes from the same place as the address of the computer. */
    static boolean isSame(String address, Uri uri) {
        return !address.isEmpty() && origin(uri).equals(origin(Uri.parse(address)));
    }
}