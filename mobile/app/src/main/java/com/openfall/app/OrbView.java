package com.openfall.app;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.RadialGradient;
import android.graphics.Shader;
import android.graphics.SweepGradient;
import android.view.View;
import android.view.animation.LinearInterpolator;

/** The orb above other apps. It moves only while something is going on. */
final class OrbView extends View {
    private static final int[] COLORS =
            {0xFF4A7BFF, 0xFF9D6BFF, 0xFFFF8FB1, 0xFF58D3E8, 0xFF4A7BFF};
    private static final int[] ASKING = {0xFFFFB86B, 0xFFFF8D78, 0xFFFFB86B};

    private final Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint shine = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint wave = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Matrix turn = new Matrix();
    private final ValueAnimator clock = ValueAnimator.ofFloat(0, 1);
    private String state = "idle";
    private float level;
    private float shown;
    private Shader colors;
    private Shader asking;

    OrbView(Context context) {
        super(context);
        wave.setStyle(Paint.Style.STROKE);
        clock.setInterpolator(new LinearInterpolator());
        clock.setRepeatCount(ValueAnimator.INFINITE);
        clock.addUpdateListener(animation -> invalidate());
        setContentDescription(context.getString(R.string.assistant));
    }

    void setState(String next) {
        if (next.equals(state)) {
            return;
        }
        state = next;
        level = 0;
        clock.cancel();
        if (!state.equals("idle") && isAttachedToWindow() && ValueAnimator.areAnimatorsEnabled()) {
            clock.setDuration(state.equals("working") ? 1100 : 2600);
            clock.start();
        }
        invalidate();
    }

    void setLevel(float value) {
        level = value;
    }

    @Override
    protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
        float x = width / 2f;
        float y = height / 2f;
        colors = new SweepGradient(x, y, COLORS, null);
        asking = new SweepGradient(x, y, ASKING, null);
        shine.setShader(new RadialGradient(x * 0.75f, y * 0.7f, width * 0.34f,
                0xE0FFFFFF, 0x10FFFFFF, Shader.TileMode.CLAMP));
    }

    @Override
    protected void onDraw(Canvas canvas) {
        float x = getWidth() / 2f;
        float y = getHeight() / 2f;
        float time = clock.isRunning() ? (float) clock.getAnimatedValue() : 0;
        float beat = (float) Math.sin(time * 2 * Math.PI);
        shown += (level - shown) * 0.3f;

        float size = getWidth() * 0.36f;
        if (state.equals("listening")) {
            size *= 0.9f + shown * 0.35f;
        } else if (state.equals("speaking")) {
            size *= 1 + beat * 0.07f;
        }
        Shader shader = state.equals("asking") ? asking : colors;
        turn.setRotate(time * 360, x, y);
        shader.setLocalMatrix(turn);
        ring.setShader(shader);
        if (state.equals("listening") || state.equals("asking")) {
            wave.setShader(shader);
            wave.setStrokeWidth(getWidth() * 0.03f);
            wave.setAlpha(Math.round(160 * (1 - time)));
            canvas.drawCircle(x, y, size + (getWidth() * 0.48f - size) * time, wave);
        }
        canvas.drawCircle(x, y, size, ring);
        canvas.drawCircle(x, y, size * 0.74f, shine);
    }

    @Override
    protected void onDetachedFromWindow() {
        clock.cancel();
        super.onDetachedFromWindow();
    }
}