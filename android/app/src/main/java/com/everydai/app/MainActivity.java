package com.everydai.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.res.AssetManager;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/**
 * Full-screen mobile-responsive WebView host for KitaPelita.
 * Extracts bundled offline docs on first launch, runs LocalServer on 127.0.0.1,
 * handles Android 15 edge-to-edge insets, JS theme sync for system bars,
 * 1-2 click in-app APK updates via ApkFileProvider, and back navigation.
 */
public class MainActivity extends Activity {
    private FrameLayout rootView;
    private WebView webView;
    private LocalServer localServer;

    private final class AndroidBridge {
        @JavascriptInterface
        public void setTheme(final boolean dark) {
            runOnUiThread(() -> applySystemBarsTheme(dark));
        }
    }

    @SuppressWarnings("deprecation")
    private void applySystemBarsTheme(boolean dark) {
        int shellColor = Color.parseColor(dark ? "#121216" : "#FFFFFF");
        int navColor = Color.parseColor(dark ? "#18171C" : "#FFFFFF");
        if (rootView != null) rootView.setBackgroundColor(shellColor);
        if (webView != null) webView.setBackgroundColor(shellColor);
        Window win = getWindow();
        if (win == null) return;
        win.setStatusBarColor(shellColor);
        win.setNavigationBarColor(navColor);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController ctrl = win.getInsetsController();
            if (ctrl != null) {
                int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                ctrl.setSystemBarsAppearance(dark ? 0 : mask, mask);
            }
        } else {
            View decor = win.getDecorView();
            int flags = decor.getSystemUiVisibility();
            if (dark) {
                flags &= ~View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    flags &= ~View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                }
            } else {
                flags |= View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
                }
            }
            decor.setSystemUiVisibility(flags);
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    @SuppressWarnings("deprecation")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        Window win = getWindow();
        if (win != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            WindowManager.LayoutParams lp = win.getAttributes();
            lp.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            win.setAttributes(lp);
        }

        rootView = new FrameLayout(this);
        rootView.setBackgroundColor(Color.parseColor("#FFFFFF"));
        rootView.setFitsSystemWindows(false);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#FFFFFF"));
        webView.setLayoutParams(new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));

        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setAllowFileAccess(true);
        ws.setUseWideViewPort(true);
        ws.setLoadWithOverviewMode(true);
        ws.setSupportZoom(false);
        ws.setBuiltInZoomControls(false);
        ws.setDisplayZoomControls(false);
        ws.setCacheMode(WebSettings.LOAD_DEFAULT);

        webView.addJavascriptInterface(new AndroidBridge(), "KitaPelitaAndroid");
        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onCloseWindow(WebView window) {
                finish();
            }
        });

        rootView.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                Insets sys = insets.getInsets(
                        WindowInsets.Type.systemBars()
                                | WindowInsets.Type.displayCutout()
                                | WindowInsets.Type.ime()
                );
                v.setPadding(sys.left, sys.top, sys.right, sys.bottom);
                return WindowInsets.CONSUMED;
            } else {
                v.setPadding(
                        insets.getSystemWindowInsetLeft(),
                        insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(),
                        insets.getSystemWindowInsetBottom()
                );
                return insets.consumeSystemWindowInsets();
            }
        });
        rootView.addOnAttachStateChangeListener(new View.OnAttachStateChangeListener() {
            @Override
            public void onViewAttachedToWindow(View v) {
                v.requestApplyInsets();
            }

            @Override
            public void onViewDetachedFromWindow(View v) {}
        });

        rootView.addView(webView);
        setContentView(rootView);
        applySystemBarsTheme(false);
        rootView.requestApplyInsets();
        rootView.post(() -> { if (rootView != null) rootView.requestApplyInsets(); });

        File baseDir = getFilesDir();
        copyAssetsIfMissing("profiles", new File(baseDir, "profiles"));
        copySingleAsset("VERSION", new File(baseDir, "VERSION"), true);
        copySingleAsset("CHANGELOG.md", new File(baseDir, "CHANGELOG.md"), true);
        new File(baseDir, "output").mkdirs();

        String indexHtml = readAssetText("www/index.html");
        File nativeLibDir = new File(getApplicationInfo().nativeLibraryDir);
        localServer = new LocalServer(
                getApplicationContext(),
                baseDir,
                nativeLibDir,
                indexHtml,
                () -> runOnUiThread(this::finish),
                apkFile -> runOnUiThread(() -> installApk(apkFile))
        );
        try {
            int port = localServer.start();
            webView.loadUrl("http://127.0.0.1:" + port + "/");
        } catch (IOException e) {
            Toast.makeText(this, "Gagal memulai server lokal: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private void installApk(File apkFile) {
        if (apkFile == null || !apkFile.isFile()) {
            Toast.makeText(this, "File update APK tidak ditemukan.", Toast.LENGTH_LONG).show();
            return;
        }
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !getPackageManager().canRequestPackageInstalls()) {
                Toast.makeText(this, "Aktifkan izin 'Install unknown apps' untuk KitaPelita, lalu tap Install Update lagi.", Toast.LENGTH_LONG).show();
                Intent perm = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + getPackageName()));
                perm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(perm);
                return;
            }
            Uri contentUri = Uri.parse("content://" + ApkFileProvider.AUTHORITY + "/" + apkFile.getName());
            Intent installIntent = new Intent(Intent.ACTION_VIEW);
            installIntent.setDataAndType(contentUri, "application/vnd.android.package-archive");
            installIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivity(installIntent);
        } catch (Exception e) {
            Toast.makeText(this, "Gagal membuka installer: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private void copyAssetsIfMissing(String assetPath, File destDir) {
        AssetManager am = getAssets();
        try {
            String[] list = am.list(assetPath);
            if (list == null || list.length == 0) {
                copySingleAsset(assetPath, destDir, false);
                return;
            }
            destDir.mkdirs();
            for (String item : list) {
                copyAssetsIfMissing(assetPath + "/" + item, new File(destDir, item));
            }
        } catch (IOException ignored) {}
    }

    private void copySingleAsset(String assetPath, File destFile, boolean overwrite) {
        if (!overwrite && destFile.exists()) return;
        File parent = destFile.getParentFile();
        if (parent != null) parent.mkdirs();
        try (InputStream in = getAssets().open(assetPath);
             FileOutputStream out = new FileOutputStream(destFile)) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
        } catch (IOException ignored) {}
    }

    private String readAssetText(String assetPath) {
        try (InputStream in = getAssets().open(assetPath);
             ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) != -1) baos.write(buf, 0, n);
            return baos.toString(StandardCharsets.UTF_8.name());
        } catch (IOException e) {
            return "<html><body style='background:#171717;color:#fff;font-family:sans-serif;padding:24px'><h2>Gagal memuat UI</h2></body></html>";
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (rootView != null) rootView.requestApplyInsets();
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (localServer != null) {
            localServer.stop();
            localServer = null;
        }
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }
}
