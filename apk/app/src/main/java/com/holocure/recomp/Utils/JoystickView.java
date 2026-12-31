package com.holocure.recomp;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.util.AttributeSet;
import android.view.MotionEvent;
import android.view.View;

/**
 * On-screen analog stick.
 *
 * Reports a vector in [-1, 1] per axis (x right-positive, y down-positive),
 * normalised by the knob's travel radius and clamped to the unit circle, with
 * a radial dead zone and a response curve so small thumb movements give small
 * values instead of instantly saturating.
 */
public class JoystickView extends View {
    // Tuning
    private static final float KNOB_FRACTION = 0.42f;  // knob diameter / view size
    private static final float DEAD_ZONE     = 0.15f;  // fraction of travel ignored around the centre
    private static final float CURVE         = 1.6f;   // >1: finer control near the centre

    private Bitmap background;
    private Bitmap knob;
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG | Paint.DITHER_FLAG);
    private final RectF baseRect = new RectF();
    private final RectF knobRect = new RectF();

    private float cx, cy;        // view centre
    private float knobR;         // knob radius
    private float travel;        // max knob centre offset
    private float knobX, knobY;  // current knob centre
    private boolean dragging;
    private int pointerId = -1;

    private float outX, outY;

    public JoystickView(Context context) { super(context); init(); }
    public JoystickView(Context context, AttributeSet attrs) { super(context, attrs); init(); }
    public JoystickView(Context context, AttributeSet attrs, int defStyleAttr) { super(context, attrs, defStyleAttr); init(); }
    public JoystickView(Context context, AttributeSet attrs, int defStyleAttr, int defStyleRes) {
        super(context, attrs, defStyleAttr, defStyleRes); init();
    }

    private void init() {
        background = BitmapFactory.decodeResource(getResources(), R.drawable.joystick_outer);
        knob = BitmapFactory.decodeResource(getResources(), R.drawable.joystick_inner);
    }

    @Override
    protected void onSizeChanged(int w, int h, int oldw, int oldh) {
        super.onSizeChanged(w, h, oldw, oldh);
        float size = Math.min(w, h);
        cx = w / 2f;
        cy = h / 2f;
        knobR = size * KNOB_FRACTION / 2f;
        travel = size / 2f - knobR * 0.55f;   // knob may overhang the base a little
        baseRect.set(cx - size / 2f, cy - size / 2f, cx + size / 2f, cy + size / 2f);
        recenter();
    }

    private void recenter() {
        knobX = cx;
        knobY = cy;
        outX = 0f;
        outY = 0f;
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        canvas.drawBitmap(background, null, baseRect, paint);
        knobRect.set(knobX - knobR, knobY - knobR, knobX + knobR, knobY + knobR);
        canvas.drawBitmap(knob, null, knobRect, paint);
    }

    private void moveTo(float x, float y) {
        float dx = x - cx, dy = y - cy;
        float dist = (float) Math.hypot(dx, dy);
        if (dist > travel && dist > 0f) {          // keep the knob on the circle
            dx *= travel / dist;
            dy *= travel / dist;
            dist = travel;
        }
        knobX = cx + dx;
        knobY = cy + dy;

        float n = travel > 0f ? dist / travel : 0f;          // 0..1
        float m = (n - DEAD_ZONE) / (1f - DEAD_ZONE);        // dead zone
        if (m <= 0f || dist <= 0f) {
            outX = 0f;
            outY = 0f;
        } else {
            m = (float) Math.pow(Math.min(m, 1f), CURVE);  // response curve
            outX = dx / dist * m;
            outY = dy / dist * m;
        }
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN: {
                pointerId = event.getPointerId(0);
                dragging = true;
                moveTo(event.getX(0), event.getY(0));
                break;
            }
            case MotionEvent.ACTION_MOVE: {
                if (!dragging) break;
                int idx = event.findPointerIndex(pointerId);
                if (idx < 0) break;
                moveTo(event.getX(idx), event.getY(idx));
                break;
            }
            case MotionEvent.ACTION_POINTER_UP: {
                if (event.getPointerId(event.getActionIndex()) != pointerId) return true;
                // fall through: the tracking finger lifted
            }
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_CANCEL:
            default:
                dragging = false;
                pointerId = -1;
                recenter();
                break;
        }
        invalidate();
        if (joystickChangeListener != null)
            joystickChangeListener.onJoystickChanged(outX, outY);
        return true;
    }

    public interface JoystickChangeListener {
        /** x right-positive, y down-positive, both in [-1, 1]. */
        void onJoystickChanged(float x, float y);
    }

    private JoystickChangeListener joystickChangeListener;

    public void setJoystickChangeListener(JoystickChangeListener listener) {
        joystickChangeListener = listener;
    }
}
