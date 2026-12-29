package com.openfall.app;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;

/** What the phone starts when OpenFall is chosen as its assistant. It shows nothing itself. */
public class AssistActivity extends Activity {
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (AssistantService.isOn()) {
            AssistantService.openAndListen();
        } else {
            startActivity(new Intent(this, MainActivity.class));
        }
        finish();
    }
}