package com.kore.mobile;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.List;

public class KoreService extends Service {
    public static final String ACTION_STOP = "com.kore.mobile.STOP";
    private static final String CHANNEL_ID = "kore-runtime";
    private static final int NOTIFICATION_ID = 4101;
    private static final String TAG = "KoreService";

    private static volatile String status = "Iniciando Kore...";

    private final Object processLock = new Object();
    private volatile Process process;
    private volatile boolean stopping;
    private Thread worker;

    public static String getStatus() {
        return status;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        try {
            createChannel();
            startForeground(NOTIFICATION_ID, buildNotification(status));
        } catch (Throwable error) {
            status = "Erro ao iniciar serviço: " + error;
            CrashLogger.write(this, "KoreService.onCreate", error);
            stopSelf();
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopping = true;
            setStatus("Parando Kore...");
            stopBackend();
            stopForeground(true);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (worker == null || !worker.isAlive()) {
            stopping = false;
            worker = new Thread(new Runnable() {
                @Override
                public void run() {
                    runBackendLoop();
                }
            }, "kore-backend");
            worker.start();
        }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        stopping = true;
        stopBackend();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void runBackendLoop() {
        while (!stopping) {
            try {
                RuntimeManager.prepare(this, new RuntimeManager.Progress() {
                    @Override
                    public void update(String message) {
                        setStatus(message);
                    }
                });
                if (stopping) {
                    break;
                }
                setStatus("Iniciando OpenCode e Kore...");
                ProcessBuilder builder = new ProcessBuilder(RuntimeManager.buildArgv(this));
                builder.directory(RuntimeManager.koreDir(this));
                builder.redirectErrorStream(true);
                builder.environment().putAll(RuntimeManager.buildEnv(this));
                Process started = builder.start();
                synchronized (processLock) {
                    process = started;
                }
                startLogDrain(started);
                setStatus("Kore em execução");
                int code = started.waitFor();
                synchronized (processLock) {
                    if (process == started) {
                        process = null;
                    }
                }
                if (stopping) {
                    break;
                }
                Log.w(TAG, "Backend encerrou com código " + code);
                setStatus("Kore encerrou (código " + code + "); reiniciando...");
                Thread.sleep(2000L);
            } catch (Throwable exc) {
                if (stopping) {
                    break;
                }
                Log.e(TAG, "Falha no backend", exc);
                CrashLogger.write(this, "KoreService backend", exc);
                setStatus("Erro: " + exc);
                try {
                    Thread.sleep(3000L);
                } catch (InterruptedException ignored) {
                    break;
                }
            }
        }
    }

    private void startLogDrain(final Process target) {
        Thread drain = new Thread(new Runnable() {
            @Override
            public void run() {
                File log = RuntimeManager.logFile(KoreService.this);
                File parent = log.getParentFile();
                if (parent != null) {
                    parent.mkdirs();
                }
                try (InputStream in = target.getInputStream();
                     OutputStream out = new FileOutputStream(log, true)) {
                    byte[] buffer = new byte[8192];
                    int read;
                    while ((read = in.read(buffer)) > 0) {
                        out.write(buffer, 0, read);
                    }
                } catch (Exception ignored) {
                }
            }
        }, "kore-log");
        drain.setDaemon(true);
        drain.start();
    }

    private void stopBackend() {
        Process current;
        synchronized (processLock) {
            current = process;
            process = null;
        }
        if (current == null) {
            return;
        }
        int pid = -1;
        try {
            java.lang.reflect.Field field = current.getClass().getDeclaredField("pid");
            field.setAccessible(true);
            pid = field.getInt(current);
        } catch (Exception ignored) {
        }
        if (pid > 0) {
            sendSignal("-TERM", pid);
        } else {
            current.destroy();
        }
        long deadline = System.currentTimeMillis() + 12000L;
        while (System.currentTimeMillis() < deadline) {
            try {
                current.exitValue();
                return;
            } catch (IllegalThreadStateException alive) {
                try {
                    Thread.sleep(150L);
                } catch (InterruptedException ignored) {
                    break;
                }
            }
        }
        if (pid > 0) {
            sendSignal("-KILL", pid);
        }
        current.destroy();
    }

    private void sendSignal(String signal, int pid) {
        try {
            Process kill = new ProcessBuilder("/system/bin/kill", signal, String.valueOf(pid))
                    .redirectErrorStream(true).start();
            kill.waitFor();
        } catch (Exception ignored) {
        }
    }

    private void setStatus(String message) {
        status = message;
        try {
            NotificationManager manager =
                    (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                manager.notify(NOTIFICATION_ID, buildNotification(message));
            }
        } catch (Exception ignored) {
        }
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationManager manager =
                    (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager != null) {
                NotificationChannel channel = new NotificationChannel(
                        CHANNEL_ID, "Kore", NotificationManager.IMPORTANCE_LOW);
                channel.setShowBadge(false);
                manager.createNotificationChannel(channel);
            }
        }
    }

    private Notification buildNotification(String text) {
        Intent openIntent = new Intent(this, MainActivity.class);
        openIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent contentIntent = PendingIntent.getActivity(this, 1, openIntent, flags);

        Intent stopIntent = new Intent(this, KoreService.class);
        stopIntent.setAction(ACTION_STOP);
        PendingIntent stopPending = PendingIntent.getService(this, 2, stopIntent, flags);

        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        builder.setContentTitle("Kore")
                .setContentText(text)
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setOngoing(true)
                .setContentIntent(contentIntent)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Parar", stopPending);
        return builder.build();
    }
}
