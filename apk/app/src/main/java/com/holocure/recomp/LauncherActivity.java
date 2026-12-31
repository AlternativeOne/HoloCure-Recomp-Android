package com.holocure.recomp;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.ProgressBar;
import android.widget.TextView;

import java.io.IOException;
import java.util.Locale;

/** Start screen: installs the game files from the itch.io zip and starts the game. Never loads the native library. */
public class LauncherActivity extends Activity {
    private static final String TAG = "yoyo";
    private static final int PICK_ZIP = 1;

    // static: the install outlives the activity if the user leaves mid-extract
    private static final Handler sMain = new Handler(Looper.getMainLooper());
    private static volatile boolean sBusy;
    private static volatile long sDone, sTotal;
    private static String sError;
    private static LauncherActivity sCurrent;

    private TextView mStatus, mHelp, mProgressText, mVersion;
    private ProgressBar mProgress;
    private View mProgressBox;
    private Button mInstall, mPlay;
    private GameFiles.Manifest mManifest;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // Icon tapped while the game is running: go straight back to it.
        if (RunnerActivity.CurrentActivity != null && !RunnerActivity.CurrentActivity.isFinishing()) {
            startGame();
            return;
        }

        setContentView(R.layout.launcher);
        mStatus = findViewById(R.id.launcher_status);
        mHelp = findViewById(R.id.launcher_help);
        mProgress = findViewById(R.id.launcher_progress);
        mProgressBox = findViewById(R.id.launcher_progress_box);
        mProgressText = findViewById(R.id.launcher_progress_text);
        mVersion = findViewById(R.id.launcher_version);
        mInstall = findViewById(R.id.launcher_install);
        mPlay = findViewById(R.id.launcher_play);

        try {
            mManifest = GameFiles.manifest(this);
        } catch (IOException e) {
            Log.e(TAG, "launcher: no game manifest: " + e);
        }
        String build = mManifest != null ? mManifest.build : "?";
        mHelp.setText("Download the Windows version of HoloCure (build " + build +
            ") from itch.io, then tap Install and pick the zip archive.");

        try {
            String v = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            mVersion.setText("Version: " + v);
        } catch (Exception ignored) {
        }

        mInstall.setOnClickListener(v -> pickZip());
        mPlay.setOnClickListener(v -> startGame());
    }

    @Override
    protected void onResume() {
        super.onResume();
        sCurrent = this;
        hideSystemBars();
        refresh();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideSystemBars();   // the file picker brings them back
    }

    // immersive full screen; an edge swipe shows the bars briefly
    @SuppressWarnings("deprecation")
    private void hideSystemBars() {
        getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
              | View.SYSTEM_UI_FLAG_FULLSCREEN
              | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
              | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
              | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
              | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (sCurrent == this) sCurrent = null;
    }

    private void startGame() {
        Intent i = new Intent(this, RunnerActivity.class);
        i.addFlags(Intent.FLAG_ACTIVITY_NO_ANIMATION);
        startActivity(i);
        finish();
    }

    private void pickZip() {
        Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        i.addCategory(Intent.CATEGORY_OPENABLE);
        i.setType("*/*");
        i.putExtra(Intent.EXTRA_MIME_TYPES, new String[] {
            "application/zip", "application/x-zip-compressed", "application/octet-stream"
        });
        try {
            startActivityForResult(i, PICK_ZIP);
        } catch (Exception e) {
            sError = "No file picker available on this device.";
            refresh();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != PICK_ZIP || resultCode != RESULT_OK || data == null || data.getData() == null)
            return;
        startInstall(data.getData());
    }

    private void startInstall(final Uri zip) {
        if (sBusy) return;
        sBusy = true;
        sError = null;
        sDone = 0;
        sTotal = mManifest != null ? mManifest.totalSize() : 0;
        refresh();

        final android.content.Context app = getApplicationContext();
        new Thread(() -> {
            String err = null;
            try {
                final long[] lastPost = {0};
                GameFiles.install(app, zip, (done, total) -> {
                    sDone = done;
                    sTotal = total;
                    long now = System.currentTimeMillis();
                    if (now - lastPost[0] >= 100) {
                        lastPost[0] = now;
                        sMain.post(LauncherActivity::refreshCurrent);
                    }
                });
                Log.i(TAG, "launcher: game files installed");
            } catch (IOException e) {
                err = e.getMessage() != null ? e.getMessage() : e.toString();
                Log.e(TAG, "launcher: install failed: " + e);
            } catch (Exception e) {
                err = "Install failed: " + e;
                Log.e(TAG, "launcher: install failed", e);
            }
            final String fErr = err;
            sMain.post(() -> {
                sBusy = false;
                sError = fErr;
                refreshCurrent();
            });
        }, "game-install").start();
    }

    // status line as a coloured pill, readable on the blue background
    private void setStatusColor(int argb) {
        android.graphics.drawable.GradientDrawable pill = new android.graphics.drawable.GradientDrawable();
        pill.setColor(argb);
        pill.setCornerRadius(16 * getResources().getDisplayMetrics().density);
        mStatus.setBackground(pill);
    }

    private static void refreshCurrent() {
        if (sCurrent != null) sCurrent.refresh();
    }

    private void refresh() {
        if (mStatus == null) return;
        boolean busy = sBusy;
        boolean installed = !busy && mManifest != null && GameFiles.installed(this);

        if (busy) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            mStatus.setText("Installing game files…");
            setStatusColor(0x33FFFFFF);
            long total = Math.max(sTotal, 1);
            mHelp.setVisibility(View.INVISIBLE);   // keeps its space, see launcher.xml
            mProgressBox.setVisibility(View.VISIBLE);
            mProgress.setVisibility(View.VISIBLE);
            mProgress.setProgress((int) (sDone * 1000 / total));
            mProgressText.setVisibility(View.VISIBLE);
            mProgressText.setText(String.format(Locale.US, "%d / %d MB",
                    sDone >> 20, sTotal >> 20));
        } else {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            mHelp.setVisibility(View.VISIBLE);
            mProgressBox.setVisibility(View.GONE);
            mProgress.setVisibility(View.GONE);
            mProgressText.setVisibility(View.GONE);
            if (sError != null) {
                mStatus.setText(sError);
                setStatusColor(0xE6D84343);
            } else if (mManifest == null) {
                mStatus.setText("This build is missing its game file list.");
                setStatusColor(0xE6D84343);
            } else if (installed) {
                mStatus.setText("Game files installed (build " + mManifest.build + ")");
                setStatusColor(0xF22FCF68);
            } else {
                mStatus.setText("Game files not installed");
                setStatusColor(0xE6E8923A);
            }
        }
        mInstall.setText(installed ? "Reinstall" : "Install");
        mInstall.setEnabled(!busy && mManifest != null);
        mPlay.setEnabled(installed);
    }
}
