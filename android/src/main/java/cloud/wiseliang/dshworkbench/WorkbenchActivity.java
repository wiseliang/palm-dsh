package cloud.wiseliang.dshworkbench;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.util.Base64;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.HttpAuthHandler;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

public final class WorkbenchActivity extends Activity {
    private static final String HOST = "dsh.wiseliang.autos";
    private static final String HOME = "https://" + HOST + "/palm/";
    private static final int PICK_FILE = 101;
    private static final int SAVE_FILE = 102;
    private WebView web;
    private ValueCallback<Uri[]> upload;
    private String authorization;
    private Uri download;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout screen = new LinearLayout(this);
        screen.setOrientation(LinearLayout.VERTICAL);
        screen.setBackgroundColor(Color.rgb(36, 75, 73));
        screen.setOnApplyWindowInsetsListener((view, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets safe = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout()
                    | WindowInsets.Type.ime());
                view.setPadding(safe.left, safe.top, safe.right, safe.bottom);
            } else {
                view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return WindowInsets.CONSUMED;
        });

        LinearLayout toolbar = new LinearLayout(this);
        toolbar.setGravity(android.view.Gravity.CENTER_VERTICAL);
        toolbar.setPadding(dp(16), 0, dp(8), 0);
        TextView title = new TextView(this);
        title.setText("深求工作台");
        title.setTextColor(Color.WHITE);
        title.setTextSize(17);
        toolbar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        Button refresh = new Button(this, null, android.R.attr.borderlessButtonStyle);
        refresh.setText("刷新");
        refresh.setTextColor(Color.WHITE);
        refresh.setOnClickListener(view -> {
            if (withinWorkbench(Uri.parse(web.getUrl() == null ? "" : web.getUrl()))) web.reload();
            else web.loadUrl(HOME);
        });
        toolbar.addView(refresh);
        screen.addView(toolbar, new LinearLayout.LayoutParams(-1, dp(48)));

        web = new WebView(this);
        screen.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(screen);
        screen.requestApplyInsets();
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebViewClient(new WorkbenchClient());
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                    FileChooserParams params) {
                if (!withinWorkbench(Uri.parse(view.getUrl() == null ? "" : view.getUrl()))) {
                    callback.onReceiveValue(null);
                    return true;
                }
                if (upload != null) upload.onReceiveValue(null);
                upload = callback;
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                picker.setType("*/*").addCategory(Intent.CATEGORY_OPENABLE);
                try {
                    startActivityForResult(picker, PICK_FILE);
                } catch (ActivityNotFoundException error) {
                    upload = null;
                    callback.onReceiveValue(null);
                    show("找不到系统文件选择器");
                }
                return true;
            }
        });
        web.setDownloadListener((url, agent, disposition, mime, size) ->
                chooseSaveLocation(Uri.parse(url), disposition, mime));
        web.loadUrl(HOME);
    }

    private final class WorkbenchClient extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri destination = request.getUrl();
            if (!request.isForMainFrame()) return !withinWorkbench(destination);
            if (withinWorkbench(destination)) return false;
            if (sameOrigin(destination) && "/".equals(destination.getPath())
                    && destination.getQuery() == null) {
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, destination).addCategory(Intent.CATEGORY_BROWSABLE));
                } catch (ActivityNotFoundException error) {
                    show("找不到浏览器");
                }
            }
            return true;
        }

        @Override
        public void onReceivedHttpAuthRequest(WebView view, HttpAuthHandler handler,
                String host, String realm) {
            if (!HOST.equalsIgnoreCase(host) || !"Private Harness".equals(realm)) {
                handler.cancel();
                return;
            }
            login(handler);
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame()) show("工作台连接失败，检查网络后点击刷新");
        }
    }

    private void login(HttpAuthHandler handler) {
        authorization = null;
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(24), dp(8), dp(24), dp(8));
        EditText user = new EditText(this);
        user.setSingleLine(true);
        user.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD);
        user.setHint("用户名");
        user.setText("wise");
        EditText password = new EditText(this);
        password.setSingleLine(true);
        password.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        password.setHint("入口密码");
        form.addView(user);
        form.addView(password);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("登录深求工作台")
                .setView(form).setNegativeButton("取消", (d, w) -> handler.cancel())
                .setPositiveButton("登录", null).create();
        dialog.setOnCancelListener(d -> handler.cancel());
        dialog.setOnShowListener(d -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> {
            String name = user.getText().toString().trim();
            String secret = password.getText().toString();
            if (name.isEmpty() || secret.isEmpty() || name.contains(":")) {
                password.setError("请输入有效的用户名和密码");
                return;
            }
            authorization = "Basic " + Base64.encodeToString(
                    (name + ":" + secret).getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
            handler.proceed(name, secret);
            dialog.dismiss();
        }));
        dialog.show();
    }

    private void chooseSaveLocation(Uri url, String disposition, String mime) {
        if (!withinWorkbench(url) || !url.getPath().matches("/palm/api/projects/[a-f0-9]{32}/download")) return;
        if (authorization == null) {
            show("请重新登录后再下载");
            return;
        }
        if (download != null) return;
        String name = url.getQueryParameter("name");
        if (name == null || name.trim().isEmpty() || name.contains("/") || name.contains("\\")) {
            name = URLUtil.guessFileName(url.toString(), disposition, mime);
        }
        Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        save.addCategory(Intent.CATEGORY_OPENABLE).setType("application/octet-stream");
        save.putExtra(Intent.EXTRA_TITLE, name);
        download = url;
        try {
            startActivityForResult(save, SAVE_FILE);
        } catch (ActivityNotFoundException error) {
            download = null;
            show("找不到系统保存位置选择器");
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int outcome, Intent data) {
        super.onActivityResult(requestCode, outcome, data);
        Uri chosen = outcome == RESULT_OK && data != null ? data.getData() : null;
        if (chosen != null && (!"content".equals(chosen.getScheme())
                || getPackageName().equals(chosen.getAuthority()))) chosen = null;
        if (requestCode == PICK_FILE && upload != null) {
            ValueCallback<Uri[]> callback = upload;
            upload = null;
            callback.onReceiveValue(chosen == null ? null : new Uri[]{chosen});
        } else if (requestCode == SAVE_FILE && download != null) {
            Uri source = download;
            download = null;
            if (chosen != null && authorization != null) {
                Uri destination = chosen;
                String credential = authorization;
                new Thread(() -> saveFile(source, destination, credential), "workbench-download").start();
            }
        }
    }

    private void saveFile(Uri source, Uri destination, String credential) {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(source.toString()).openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(15000);
            connection.setReadTimeout(30000);
            connection.setRequestProperty("Authorization", credential);
            if (connection.getResponseCode() != 200) throw new java.io.IOException("Download failed");
            try (InputStream input = connection.getInputStream();
                 OutputStream output = getContentResolver().openOutputStream(destination, "wt")) {
                if (output == null) throw new java.io.IOException("No output");
                byte[] buffer = new byte[16384];
                int size;
                while ((size = input.read(buffer)) != -1) output.write(buffer, 0, size);
            }
            runOnUiThread(() -> show("文件已保存"));
        } catch (Exception error) {
            runOnUiThread(() -> show("保存失败，请检查登录状态后重试"));
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static boolean sameOrigin(Uri url) {
        return "https".equals(url.getScheme()) && HOST.equalsIgnoreCase(url.getHost())
                && url.getUserInfo() == null && (url.getPort() == -1 || url.getPort() == 443);
    }

    private static boolean withinWorkbench(Uri url) {
        String path = url.getPath();
        return sameOrigin(url) && path != null && path.startsWith("/palm/")
                && !path.contains("/../") && !path.endsWith("/..");
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void show(String text) {
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show();
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        authorization = null;
        if (upload != null) upload.onReceiveValue(null);
        upload = null;
        if (web != null) {
            ((android.view.ViewGroup) web.getParent()).removeView(web);
            web.destroy();
        }
        super.onDestroy();
    }
}
