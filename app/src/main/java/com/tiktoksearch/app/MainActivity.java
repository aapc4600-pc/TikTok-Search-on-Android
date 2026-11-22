package com.tiktoksearch.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * الواجهة صفحة HTML محلية داخل WebView (assets/index.html)،
 * والبحث الفعلي يشتغل في بايثون (python/tiktok_core.py) عبر Chaquopy.
 * الصفحة تكلّم بايثون عن طريق الكائن "Android": start / poll / stop.
 */
public class MainActivity extends Activity {

    private WebView webView;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }

        webView = new WebView(this);
        setContentView(webView);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowContentAccess(false);

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                // الصفحة محلية فقط؛ أي رابط ثاني نفتحه خارج التطبيق (تيك توك فقط)
                String url = request.getUrl().toString();
                if (url.startsWith("file:///android_asset/")) {
                    return false;
                }
                openExternal(url);
                return true;
            }
        });
        webView.addJavascriptInterface(new Bridge(), "Android");
        webView.loadUrl("file:///android_asset/index.html");
    }

    @Override
    protected void onDestroy() {
        try {
            core().callAttr("stop");
        } catch (Throwable ignored) {
            // ما يهم
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    private PyObject core() {
        return Python.getInstance().getModule("tiktok_core");
    }

    /** يفتح روابط تيك توك فقط (التطبيق لو كان مثبّت، وإلا المتصفح). */
    private void openExternal(String url) {
        try {
            Uri uri = Uri.parse(url);
            String host = uri.getHost();
            boolean ok = "https".equals(uri.getScheme())
                    && host != null
                    && (host.equals("tiktok.com") || host.endsWith(".tiktok.com"));
            if (ok) {
                startActivity(new Intent(Intent.ACTION_VIEW, uri));
            }
        } catch (Exception ignored) {
            // ما يهم
        }
    }

    private void keepScreenOn(final boolean on) {
        runOnUiThread(() -> {
            if (on) {
                getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            } else {
                getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            }
        });
    }

    private static String errorJson(String message) {
        try {
            JSONObject o = new JSONObject();
            o.put("ok", false);
            o.put("running", false);
            o.put("done", true);
            o.put("stopped", false);
            o.put("error", message);
            o.put("scanned", 0);
            o.put("matched", 0);
            o.put("new", new JSONArray());
            return o.toString();
        } catch (JSONException e) {
            return "{\"ok\":false,\"running\":false,\"done\":true,\"error\":\"internal\",\"new\":[]}";
        }
    }

    /** الكائن اللي تشوفه الصفحة باسم Android (دوالها تشتغل في خيط خلفي). */
    public class Bridge {

        @JavascriptInterface
        public String start(String username, String query, String mode, boolean loose, int maxItems) {
            try {
                String r = core().callAttr("start", username, query, mode, loose, maxItems).toString();
                if (new JSONObject(r).optBoolean("ok", false)) {
                    keepScreenOn(true);
                }
                return r;
            } catch (Throwable t) {
                return errorJson("خطأ داخلي في التطبيق: " + t);
            }
        }

        @JavascriptInterface
        public String poll() {
            try {
                String r = core().callAttr("poll").toString();
                if (new JSONObject(r).optBoolean("done", false)) {
                    keepScreenOn(false);
                }
                return r;
            } catch (Throwable t) {
                keepScreenOn(false);
                return errorJson("خطأ داخلي في التطبيق: " + t);
            }
        }

        @JavascriptInterface
        public void stop() {
            try {
                core().callAttr("stop");
            } catch (Throwable ignored) {
                // ما يهم
            }
        }

        @JavascriptInterface
        public void openUrl(final String url) {
            runOnUiThread(() -> openExternal(url));
        }

        @JavascriptInterface
        public void copy(final String text) {
            runOnUiThread(() -> {
                ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                if (cm != null) {
                    cm.setPrimaryClip(ClipData.newPlainText("tiktok", text));
                }
            });
        }

        @JavascriptInterface
        public void share(final String text) {
            runOnUiThread(() -> {
                try {
                    Intent send = new Intent(Intent.ACTION_SEND);
                    send.setType("text/plain");
                    send.putExtra(Intent.EXTRA_TEXT, text);
                    startActivity(Intent.createChooser(send, "حفظ / مشاركة النتائج"));
                } catch (Exception ignored) {
                    // لو النص كبير مرة تعذّرت المشاركة؛ الصفحة فيها زر نسخ
                }
            });
        }
    }
}
