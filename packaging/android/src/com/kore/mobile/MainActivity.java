package com.kore.mobile;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.webkit.CookieManager;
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
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import java.io.File;
import java.io.PrintWriter;
import java.io.RandomAccessFile;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

public class MainActivity extends Activity {
    private static final int FILE_CHOOSER_REQUEST = 1001;
    private static final long STARTUP_HINT_DELAY_MS = 45000L;
    private static final long PAGE_LOAD_TIMEOUT_MS = 15000L;
    private static final long PROXY_RECHECK_DELAY_MS = 500L;
    private static final String TAG = "Kore";

    private WebView webView;
    private LinearLayout overlay;
    private TextView statusView;
    private ProgressBar progressBar;
    private Button retryButton;
    private Button diagButton;
    private ValueCallback<Uri[]> filePathCallback;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private volatile boolean alive = true;
    private boolean loadingPage = false;
    private boolean loadFailed = false;
    private boolean pageShown = false;
    private volatile boolean proxyReady = false;
    private volatile boolean proxyChecking = false;
    private volatile boolean opencodeReady = false;
    private long pollStartedAt = 0L;
    private long tokenSeenAt = 0L;
    private long lastProxyDiagAt = 0L;
    private int loadAttempt = 0;
    private long loadStartedAt = 0L;
    private int consecutiveFailures = 0;
    private String lastError = "";
    private String lastLoadedUrl = "";
    private final StringBuilder diag = new StringBuilder();
    private final Object diagLock = new Object();

    private final Runnable loadWatchdog = new Runnable() {
        @Override
        public void run() {
            if (!alive || pageShown || !loadingPage) {
                return;
            }
            if (System.currentTimeMillis() - loadStartedAt >= PAGE_LOAD_TIMEOUT_MS) {
                diag("page load timeout attempt=" + loadAttempt + " url=" + stripQuery(lastLoadedUrl));
                handleLoadFailure("tempo esgotado ao carregar a página");
            } else {
                handler.postDelayed(this, 1000L);
            }
        }
    };

    private final Runnable pollRunnable = new Runnable() {
        @Override
        public void run() {
            if (!alive || pageShown) {
                return;
            }
            if (loadingPage) {
                setOverlay(connectingText());
                handler.removeCallbacks(pollRunnable);
                handler.postDelayed(pollRunnable, 500L);
                return;
            }
            if (pollStartedAt == 0L) {
                pollStartedAt = System.currentTimeMillis();
            }
            String token = RuntimeManager.readToken(MainActivity.this);
            if (token != null) {
                long now = System.currentTimeMillis();
                if (tokenSeenAt == 0L) {
                    tokenSeenAt = now;
                    diag("access token ready (len=" + token.length() + ")");
                }
                if (now - tokenSeenAt < 600L) {
                    setOverlay(connectingText());
                    handler.postDelayed(this, 250L);
                    return;
                }
                if (!proxyReady) {
                    setOverlay(connectingText());
                    if (!proxyChecking) {
                        proxyChecking = true;
                        new Thread(new Runnable() {
                            @Override
                            public void run() {
                                final boolean up = RuntimeManager.isOpencodeReady();
                                final boolean proxyUp = up || RuntimeManager.isProxyUp();
                                handler.post(new Runnable() {
                                    @Override
                                    public void run() {
                                        proxyChecking = false;
                                        if (!alive || pageShown) {
                                            return;
                                        }
                                        opencodeReady = up;
                                        if (up) {
                                            proxyReady = true;
                                            diag("opencode ready on port " + RuntimeManager.OPENCODE_PORT);
                                            handler.removeCallbacks(pollRunnable);
                                            handler.postDelayed(pollRunnable, 150L);
                                        } else {
                                            long now = System.currentTimeMillis();
                                            if (now - lastProxyDiagAt > 5000L) {
                                                lastProxyDiagAt = now;
                                                diag("opencode not ready yet (proxy="
                                                        + proxyUp + ")");
                                            }
                                            handler.postDelayed(pollRunnable, PROXY_RECHECK_DELAY_MS);
                                        }
                                    }
                                });
                            }
                        }, "kore-proxy-check").start();
                    } else {
                        handler.postDelayed(this, 300L);
                    }
                    return;
                }
                setOverlay(connectingText());
                String url = "http://127.0.0.1:" + RuntimeManager.MOBILE_PORT
                        + "/__kore/login?t=" + Uri.encode(token);
                loadAttempt++;
                lastLoadedUrl = url;
                lastError = "";
                loadFailed = false;
                loadingPage = true;
                loadStartedAt = System.currentTimeMillis();
                diag("loading login url attempt=" + loadAttempt);
                handler.removeCallbacks(loadWatchdog);
                handler.postDelayed(loadWatchdog, PAGE_LOAD_TIMEOUT_MS + 1000L);
                webView.loadUrl(url);
                return;
            }
            String status = KoreService.getStatus();
            setOverlay(status != null ? status : "Iniciando Kore...");
            if (System.currentTimeMillis() - pollStartedAt > STARTUP_HINT_DELAY_MS) {
                retryButton.setVisibility(View.VISIBLE);
                diagButton.setVisibility(View.VISIBLE);
                setOverlay("Kore ainda está iniciando. Aguarde ou tente novamente.");
            }
            handler.postDelayed(this, 500L);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        try {
            diag("MainActivity.onCreate");
            buildUi(savedInstanceState);
        } catch (Throwable error) {
            CrashLogger.write(this, "MainActivity.onCreate", error);
            showFatal(error);
        }
    }

    private void showFatal(Throwable error) {
        StringWriter trace = new StringWriter();
        error.printStackTrace(new PrintWriter(trace));
        TextView view = new TextView(this);
        view.setBackgroundColor(Color.rgb(15, 17, 21));
        view.setTextColor(Color.rgb(255, 120, 120));
        view.setTextSize(12f);
        view.setPadding(32, 64, 32, 32);
        view.setText("Kore falhou ao iniciar:\n\n" + trace.toString());
        setContentView(view);
    }

    private void buildUi(Bundle savedInstanceState) {
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        Window window = getWindow();
        window.setStatusBarColor(Color.rgb(15, 17, 21));
        window.setNavigationBarColor(Color.rgb(15, 17, 21));

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(15, 17, 21));

        webView = new WebView(this);
        webView.setBackgroundColor(Color.rgb(15, 17, 21));
        webView.setVisibility(View.INVISIBLE);
        configureWebView();
        root.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        overlay = new LinearLayout(this);
        overlay.setOrientation(LinearLayout.VERTICAL);
        overlay.setGravity(android.view.Gravity.CENTER);
        overlay.setPadding(48, 48, 48, 48);
        overlay.setBackgroundColor(Color.rgb(15, 17, 21));

        progressBar = new ProgressBar(this);
        overlay.addView(progressBar, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        statusView = new TextView(this);
        statusView.setTextColor(Color.rgb(235, 238, 245));
        statusView.setTextSize(16f);
        statusView.setGravity(android.view.Gravity.CENTER);
        statusView.setPadding(0, 28, 0, 20);
        statusView.setText("Iniciando Kore...");
        overlay.addView(statusView, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        retryButton = new Button(this);
        retryButton.setText("Tentar novamente");
        retryButton.setVisibility(View.GONE);
        retryButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                retry();
            }
        });
        overlay.addView(retryButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        diagButton = new Button(this);
        diagButton.setText("Salvar diagnóstico");
        diagButton.setVisibility(View.GONE);
        diagButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                saveDiagnostics();
            }
        });
        overlay.addView(diagButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        root.addView(overlay, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);

        startKoreService();
        handler.post(pollRunnable);
    }

    private void configureWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setUserAgentString(settings.getUserAgentString() + " KoreAndroid/1.0");

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            cookies.setAcceptThirdPartyCookies(webView, true);
        }

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                    FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                }
                filePathCallback = callback;
                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                try {
                    startActivityForResult(Intent.createChooser(intent, "Escolher arquivo"),
                            FILE_CHOOSER_REQUEST);
                } catch (ActivityNotFoundException exc) {
                    filePathCallback = null;
                    return false;
                }
                return true;
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String host = uri.getHost();
                if ("127.0.0.1".equals(host) || "localhost".equals(host)) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (ActivityNotFoundException ignored) {
                }
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                if (!loadingPage || loadFailed || !isLocalUrl(url)) {
                    return;
                }
                final int attempt = loadAttempt;
                final String finishedUrl = url;
                diag("onPageFinished attempt=" + attempt + " url=" + stripQuery(finishedUrl));
                handler.postDelayed(new Runnable() {
                    @Override
                    public void run() {
                        if (!alive || pageShown || !loadingPage || loadFailed
                                || attempt != loadAttempt) {
                            return;
                        }
                        handler.removeCallbacks(loadWatchdog);
                        CookieManager.getInstance().flush();
                        pageShown = true;
                        loadingPage = false;
                        consecutiveFailures = 0;
                        lastError = "";
                        retryButton.setVisibility(View.GONE);
                        diagButton.setVisibility(View.GONE);
                        webView.setVisibility(View.VISIBLE);
                        overlay.setVisibility(View.GONE);
                        diag("page shown attempt=" + attempt);
                    }
                }, 500L);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    String detail = error != null && error.getDescription() != null
                            ? error.getDescription().toString() : "desconhecido";
                    handleLoadFailure("erro de rede: " + detail);
                }
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest request,
                    WebResourceResponse errorResponse) {
                if (request.isForMainFrame() && errorResponse != null
                        && errorResponse.getStatusCode() >= 400) {
                    int code = errorResponse.getStatusCode();
                    String suffix = (code == 401 || code == 403) ? " (token rejeitado)" : "";
                    handleLoadFailure("HTTP " + code + suffix);
                }
            }
        });
    }

    private boolean isLocalUrl(String url) {
        if (url == null) {
            return false;
        }
        String prefix = "http://127.0.0.1:" + RuntimeManager.MOBILE_PORT;
        String alt = "http://localhost:" + RuntimeManager.MOBILE_PORT;
        return url.startsWith(prefix) || url.startsWith(alt);
    }

    private void handleLoadFailure(String reason) {
        lastError = reason == null ? "erro desconhecido" : reason;
        consecutiveFailures++;
        loadingPage = false;
        loadFailed = true;
        pageShown = false;
        handler.removeCallbacks(loadWatchdog);
        if (webView != null) {
            webView.stopLoading();
            webView.setVisibility(View.INVISIBLE);
        }
        diag("load failure #" + consecutiveFailures + ": " + lastError);
        if (consecutiveFailures >= 3) {
            retryButton.setVisibility(View.VISIBLE);
            diagButton.setVisibility(View.VISIBLE);
        }
        resetPoll(connectingText());
    }

    private String connectingText() {
        if (consecutiveFailures >= 2 && lastError != null && !lastError.isEmpty()) {
            return "Conectando ao Kore... (" + lastError + ")";
        }
        if (tokenSeenAt > 0L && !opencodeReady) {
            return "Iniciando o OpenCode...";
        }
        return "Conectando ao Kore...";
    }

    private void startKoreService() {
        Intent service = new Intent(this, KoreService.class);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(service);
        } else {
            startService(service);
        }
    }

    private void setOverlay(String message) {
        statusView.setText(message);
    }

    private void resetPoll(String message) {
        handler.removeCallbacks(pollRunnable);
        handler.removeCallbacks(loadWatchdog);
        proxyReady = false;
        proxyChecking = false;
        opencodeReady = false;
        pollStartedAt = System.currentTimeMillis();
        tokenSeenAt = 0L;
        setOverlay(message);
        webView.setVisibility(View.INVISIBLE);
        overlay.setVisibility(View.VISIBLE);
        handler.postDelayed(pollRunnable, 500L);
    }

    private void retry() {
        diag("retry requested");
        retryButton.setVisibility(View.GONE);
        diagButton.setVisibility(View.GONE);
        pollStartedAt = 0L;
        tokenSeenAt = 0L;
        pageShown = false;
        loadingPage = false;
        loadFailed = false;
        proxyReady = false;
        proxyChecking = false;
        consecutiveFailures = 0;
        lastError = "";
        lastLoadedUrl = "";
        startKoreService();
        resetPoll("Iniciando Kore...");
    }

    private void diag(String message) {
        String line = new SimpleDateFormat("HH:mm:ss.SSS", Locale.US).format(new Date())
                + " " + message;
        Log.i(TAG, message);
        synchronized (diagLock) {
            if (diag.length() > 24000) {
                diag.delete(0, diag.length() - 16000);
            }
            diag.append(line).append('\n');
        }
    }

    private void saveDiagnostics() {
        diag("saving diagnostics requested");
        new Thread(new Runnable() {
            @Override
            public void run() {
                final String report = buildReport();
                CrashLogger.publish(MainActivity.this, "Kore-debug.txt", "text/plain", report);
                handler.post(new Runnable() {
                    @Override
                    public void run() {
                        Toast.makeText(MainActivity.this,
                                "Diagnóstico salvo em Download/Kore-debug.txt",
                                Toast.LENGTH_LONG).show();
                    }
                });
            }
        }, "kore-diag").start();
    }

    private String buildReport() {
        StringBuilder out = new StringBuilder();
        out.append("Kore Mobile diagnostics\n");
        out.append("Time: ").append(new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
                .format(new Date())).append('\n');
        out.append("Android: ").append(Build.VERSION.RELEASE).append(" (SDK ")
                .append(Build.VERSION.SDK_INT).append(")\n");
        out.append("Device: ").append(Build.MANUFACTURER).append(' ')
                .append(Build.MODEL).append('\n');
        try {
            android.content.pm.PackageInfo info = getPackageManager()
                    .getPackageInfo(getPackageName(), 0);
            out.append("Version: ").append(info.versionName).append(" (")
                    .append(info.versionCode).append(")\n");
        } catch (Throwable ignored) {
        }
        File tokenFile = RuntimeManager.tokenFile(this);
        out.append("Token file: ").append(tokenFile.getAbsolutePath())
                .append(" exists=").append(tokenFile.isFile())
                .append(" size=").append(tokenFile.length()).append('\n');
        out.append("Proxy up: ").append(RuntimeManager.isProxyUp())
                .append(" | OpenCode ready: ").append(opencodeReady).append('\n');
        out.append("Service status: ").append(KoreService.getStatus()).append('\n');
        out.append("State: pageShown=").append(pageShown)
                .append(" loadingPage=").append(loadingPage)
                .append(" loadFailed=").append(loadFailed)
                .append(" failures=").append(consecutiveFailures)
                .append(" attempt=").append(loadAttempt).append('\n');
        out.append("Last URL: ").append(stripQuery(lastLoadedUrl)).append('\n');
        out.append("Last error: ").append(lastError).append('\n');
        out.append("--- events ---\n");
        synchronized (diagLock) {
            out.append(diag);
        }
        out.append("--- app.log tail ---\n");
        out.append(sanitize(readLogTail(RuntimeManager.logFile(this), 8192)));
        out.append('\n');
        return out.toString();
    }

    private static String stripQuery(String url) {
        if (url == null) {
            return "";
        }
        int idx = url.indexOf('?');
        return idx >= 0 ? url.substring(0, idx) : url;
    }

    private static String readLogTail(File file, int maxBytes) {
        if (file == null || !file.isFile()) {
            return "(sem log)\n";
        }
        try (RandomAccessFile raf = new RandomAccessFile(file, "r")) {
            long length = raf.length();
            long start = Math.max(0L, length - maxBytes);
            raf.seek(start);
            byte[] buffer = new byte[(int) (length - start)];
            raf.readFully(buffer);
            return new String(buffer, StandardCharsets.UTF_8);
        } catch (Throwable error) {
            return "(falha ao ler log: " + error + ")\n";
        }
    }

    private static String sanitize(String text) {
        if (text == null) {
            return "";
        }
        String value = text;
        value = value.replaceAll("([?&]t=)[^&\\s\"']+", "$1***");
        value = value.replaceAll("(?i)(Bearer\\s+)[A-Za-z0-9._~+/=-]+", "$1***");
        value = value.replaceAll(
                "(?i)((?:token|password|api[_-]?key|authorization)[\"'\\s:=]+)[A-Za-z0-9._~+/=-]{12,}",
                "$1***");
        return value;
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == FILE_CHOOSER_REQUEST) {
            if (filePathCallback != null) {
                Uri result = null;
                if (resultCode == RESULT_OK && data != null) {
                    result = data.getData();
                }
                filePathCallback.onReceiveValue(result == null ? null : new Uri[] { result });
                filePathCallback = null;
            }
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    protected void onResume() {
        super.onResume();
        alive = true;
        if (!pageShown) {
            handler.removeCallbacks(pollRunnable);
            handler.post(pollRunnable);
        }
    }

    @Override
    protected void onDestroy() {
        alive = false;
        handler.removeCallbacks(pollRunnable);
        handler.removeCallbacks(loadWatchdog);
        if (webView != null) {
            webView.stopLoading();
            webView.destroy();
        }
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            moveTaskToBack(true);
        }
    }
}
