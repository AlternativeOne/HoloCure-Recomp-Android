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

/** 4-way menu D-pad; sliding between directions works and the dominant axis wins. */
public class DPadView extends View {
    public static final int NONE = -1, UP = 0, RIGHT = 1, DOWN = 2, LEFT = 3;
    private static final float DEAD_ZONE = 0.18f;   // fraction of the radius

    private Bitmap pad;
    private Bitmap highlight;   // one arm lit (UP); rotated for the others
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final RectF rect = new RectF();
    private int dir = NONE;
    private int pointerId = -1;

    public interface Listener { void onDirection(int pressed, int released); }
    private Listener listener;
    public void setListener(Listener l) { listener = l; }

    public DPadView(Context c) { super(c); init(); }
    public DPadView(Context c, AttributeSet a) { super(c, a); init(); }
    public DPadView(Context c, AttributeSet a, int s) { super(c, a, s); init(); }

    private void init() {
        pad = BitmapFactory.decodeResource(getResources(), R.drawable.dpad);
        highlight = BitmapFactory.decodeResource(getResources(), R.drawable.dpad_up_lit);
    }

    @Override
    protected void onSizeChanged(int w, int h, int ow, int oh) {
        super.onSizeChanged(w, h, ow, oh);
        float s = Math.min(w, h);
        rect.set((w - s) / 2f, (h - s) / 2f, (w + s) / 2f, (h + s) / 2f);
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        canvas.drawBitmap(pad, null, rect, paint);
        if (dir != NONE) {
            canvas.save();
            canvas.rotate(90f * dir, rect.centerX(), rect.centerY());
            canvas.drawBitmap(highlight, null, rect, paint);
            canvas.restore();
        }
    }

    private int dirAt(float x, float y) {
        float dx = x - rect.centerX(), dy = y - rect.centerY();
        float r = rect.width() / 2f;
        if (Math.hypot(dx, dy) < r * DEAD_ZONE) return NONE;
        if (Math.abs(dx) > Math.abs(dy)) return dx > 0 ? RIGHT : LEFT;
        return dy > 0 ? DOWN : UP;
    }

    private void setDir(int d) {
        if (d == dir) return;
        int old = dir;
        dir = d;
        invalidate();
        if (listener != null) listener.onDirection(d, old);
    }

    @Override
    public boolean onTouchEvent(MotionEvent e) {
        switch (e.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                pointerId = e.getPointerId(0);
                setDir(dirAt(e.getX(0), e.getY(0)));
                break;
            case MotionEvent.ACTION_MOVE: {
                int i = e.findPointerIndex(pointerId);
                if (i >= 0) setDir(dirAt(e.getX(i), e.getY(i)));
                break;
            }
            case MotionEvent.ACTION_POINTER_UP:
                if (e.getPointerId(e.getActionIndex()) != pointerId) return true;
                // fall through
            default:
                pointerId = -1;
                setDir(NONE);
                break;
        }
        return true;
    }
}
