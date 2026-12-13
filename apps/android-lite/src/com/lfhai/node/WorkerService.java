package com.lfhai.node;

import android.app.ActivityManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.concurrent.atomic.AtomicInteger;

public class WorkerService extends Service {
    static final String PREFS = "lfhai";
    static final String KEY_CONTROLLER = "controller";
    static final String KEY_NODE_ID = "node_id";
    static final String KEY_NODE_SECRET = "node_secret";
    static final String KEY_STATUS = "status";
    static final String KEY_HINT = "controller_hint";
    static final String KEY_LAST_BEAT = "last_beat";
    static final String KEY_RPC_MEMORY = "rpc_memory_mb";
    static final String KEY_TRANSPORT = "transport";
    static final String KEY_HUB_NAME = "hub_name";
    private static final String CHANNEL_ID = "lfhai-worker";
    private static final int NOTIFICATION_ID = 1;
    private static final int RPC_PORT = 50053;
    private static final int RPC_MEMORY_MIN_MB = 512;
    private static final int RPC_MEMORY_MAX_MB = 4096;

    private volatile boolean running = true;
    private final AtomicInteger generation = new AtomicInteger(0);
    private Thread workerThread;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;
    private String rpcEndpoint = "";

    @Override
    public void onCreate() {
        super.onCreate();
        createChannel();
        Notification notification = buildNotification("Starting...");
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                    NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }

        PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "lfhai:worker");
        wakeLock.acquire();
        WifiManager wifi = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        wifiLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "lfhai-worker");
        wifiLock.acquire();

        WatchdogReceiver.schedule(this);
        startWorkerThread();
    }

    private void startWorkerThread() {
        running = true;
        final int gen = generation.incrementAndGet();
        if (workerThread != null && workerThread.isAlive()) {
            workerThread.interrupt();
        }
        workerThread =
                new Thread(
                        new Runnable() {
                            @Override
                            public void run() {
                                runWorker(gen);
                            }
                        });
        workerThread.start();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && intent.getBooleanExtra("restart", false)) {
            startWorkerThread();
        }
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onDestroy() {
        running = false;
        generation.incrementAndGet();
        if (wakeLock != null) {
            wakeLock.release();
        }
        if (wifiLock != null) {
            wifiLock.release();
        }
        super.onDestroy();
    }

    private boolean current(int gen) {
        return running && gen == generation.get();
    }

    private void runWorker(int gen) {
        while (current(gen)) {
            try {
                runSession(gen);
            } catch (InterruptedException e) {
                return;
            } catch (Throwable t) {
                if (!current(gen)) {
                    return;
                }
                setStatus(gen, "Recovering: " + t.getClass().getSimpleName());
                try {
                    Thread.sleep(3000);
                } catch (InterruptedException e) {
                    return;
                }
            }
        }
    }

    private void runSession(int gen) throws InterruptedException {
        SharedPreferences prefs = getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        boolean rpcStarted = false;

        while (current(gen)) {
            String controller = prefs.getString(KEY_CONTROLLER, "");
            String nodeId = prefs.getString(KEY_NODE_ID, "");
            String secret = prefs.getString(KEY_NODE_SECRET, "");

            if (nodeId.isEmpty() || secret.isEmpty() || controller.isEmpty()) {
                setStatus(gen, "Searching for hub…");
                String[] joined = joinLoop(gen);
                if (joined == null) {
                    return;
                }
                controller = joined[0];
                nodeId = joined[1];
                secret = joined[2];
                prefs.edit()
                        .putString(KEY_CONTROLLER, controller)
                        .putString(KEY_NODE_ID, nodeId)
                        .putString(KEY_NODE_SECRET, secret)
                        .putString(KEY_TRANSPORT, joined[3])
                        .apply();
            }

            setStatus(gen, "Online · " + controller);
            if (!register(controller, nodeId, secret)) {
                clearCredentials(prefs);
                setStatus(gen, "Re-pairing...");
                continue;
            }
            markBeat(prefs);

            if (!rpcStarted) {
                try {
                    int memMb = rpcMemoryMb();
                    if (RpcBridge.available()
                            && RpcBridge.start("0.0.0.0", RPC_PORT, memMb)) {
                        rpcStarted = true;
                        rpcEndpoint = Net.localIp() + ":" + RPC_PORT;
                        setStatus(gen, "Online · " + controller + " · " + rpcEndpoint);
                        register(controller, nodeId, secret);
                        markBeat(prefs);
                    }
                } catch (Throwable ignored) {
                }
            }

            boolean rejoin = false;
            int misses = 0;
            while (current(gen)) {
                String response = heartbeat(controller, nodeId, secret);
                if (response != null) {
                    misses = 0;
                    markBeat(prefs);
                    if (response.contains("\"detail\"")) {
                        rejoin = true;
                        break;
                    }
                } else {
                    // Controller unreachable (USB unplugged, Wi-Fi changed,
                    // hub moved). Re-discover instead of staying pinned to a
                    // dead address.
                    misses++;
                    if (misses >= 3) {
                        rejoin = true;
                        break;
                    }
                }
                Thread.sleep(5000);
            }
            if (!rejoin) {
                return;
            }
            clearCredentials(prefs);
            setStatus(gen, "Re-pairing...");
        }
    }

    private void clearCredentials(SharedPreferences prefs) {
        prefs.edit()
                .remove(KEY_CONTROLLER)
                .remove(KEY_NODE_ID)
                .remove(KEY_NODE_SECRET)
                .apply();
    }

    private void markBeat(SharedPreferences prefs) {
        prefs.edit().putLong(KEY_LAST_BEAT, System.currentTimeMillis()).apply();
    }

    private String[] joinLoop(int gen) throws InterruptedException {
        while (current(gen)) {
            String[] joined = autoJoin();
            if (joined != null) {
                return joined;
            }
            setStatus(gen, "Searching for hub…");
            Thread.sleep(4000);
        }
        return null;
    }

    private String[] autoJoin() {
        Net.Hub hub = Net.findController(this);
        if (hub == null) {
            return null;
        }
        String body;
        try {
            JSONObject payload = new JSONObject();
            payload.put("node", nodeInfo(""));
            payload.put("client_version", "android-lite-0.4.0");
            body = payload.toString();
        } catch (Exception e) {
            return null;
        }

        String response =
                Net.httpPost(hub.base + "/api/v1/nodes/autojoin", body, null, 3000, 5000);
        if (response == null) {
            return null;
        }
        try {
            JSONObject data = new JSONObject(response);
            String nodeId = data.optString("node_id", "");
            String secret = data.optString("node_secret", "");
            if (!nodeId.isEmpty() && !secret.isEmpty()) {
                return new String[] {hub.base, nodeId, secret, hub.transport};
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    private JSONObject nodeInfo(String nodeId) throws Exception {
        JSONArray endpoints = new JSONArray();
        if (!rpcEndpoint.isEmpty()) {
            endpoints.put(
                    new JSONObject()
                            .put("endpoint", rpcEndpoint)
                            .put("backend", "cpu")
                            .put("memory_mb", rpcMemoryMb()));
        }
        JSONObject capabilities =
                new JSONObject()
                        .put("models", new JSONArray())
                        .put("backends", new JSONArray().put("llamacpp_rpc"))
                        .put("rpc_endpoints", endpoints);
        JSONObject node =
                new JSONObject()
                        .put("hostname", Build.MODEL)
                        .put(
                                "resources",
                                new JSONObject()
                                        .put("ip", Net.localIp())
                                        .put("cores", Runtime.getRuntime().availableProcessors())
                                        .put("memory_total_bytes", totalMemory())
                                        .put("memory_available_bytes", availableMemory()))
                        .put("capabilities", capabilities);
        if (nodeId != null && !nodeId.isEmpty()) {
            node.put("node_id", nodeId);
        }
        return node;
    }

    private boolean register(String controller, String nodeId, String secret) {
        try {
            String response =
                    Net.httpPost(
                            controller + "/api/v1/nodes/register",
                            nodeInfo(nodeId).toString(),
                            secret,
                            4000,
                            8000);
            return response != null && response.contains("\"node_id\"");
        } catch (Exception e) {
            return false;
        }
    }

    private String heartbeat(String controller, String nodeId, String secret) {
        try {
            JSONObject metrics =
                    new JSONObject()
                            .put("cpu_usage_pct", 0.0)
                            .put("memory_available_bytes", availableMemory())
                            .put("memory_total_bytes", totalMemory());
            JSONObject body =
                    new JSONObject().put("node_id", nodeId).put("metrics", metrics);
            return Net.httpPost(
                    controller + "/api/v1/nodes/heartbeat",
                    body.toString(),
                    secret,
                    4000,
                    8000);
        } catch (Exception e) {
            return null;
        }
    }

    static int defaultRpcMemoryMb(Context context) {
        ActivityManager.MemoryInfo info = new ActivityManager.MemoryInfo();
        ActivityManager am = (ActivityManager) context.getSystemService(Context.ACTIVITY_SERVICE);
        long totalMb = 2048;
        if (am != null) {
            am.getMemoryInfo(info);
            totalMb = info.totalMem / (1024L * 1024L);
        }
        int computed = (int) (totalMb * 35 / 100);
        return Math.max(RPC_MEMORY_MIN_MB, Math.min(RPC_MEMORY_MAX_MB, computed));
    }

    static int clampRpcMemoryMb(int value) {
        return Math.max(RPC_MEMORY_MIN_MB, Math.min(RPC_MEMORY_MAX_MB, value));
    }

    private int rpcMemoryMb() {
        int def = defaultRpcMemoryMb(this);
        int value = getSharedPreferences(PREFS, Context.MODE_PRIVATE).getInt(KEY_RPC_MEMORY, def);
        return clampRpcMemoryMb(value);
    }

    private long totalMemory() {
        ActivityManager.MemoryInfo info = new ActivityManager.MemoryInfo();
        ActivityManager am = (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
        am.getMemoryInfo(info);
        return info.totalMem;
    }

    private long availableMemory() {
        ActivityManager.MemoryInfo info = new ActivityManager.MemoryInfo();
        ActivityManager am = (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
        am.getMemoryInfo(info);
        return info.availMem;
    }

    private void setStatus(int gen, String text) {
        if (!current(gen)) {
            return;
        }
        getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_STATUS, text)
                .apply();
        NotificationManager manager =
                (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        manager.notify(NOTIFICATION_ID, buildNotification(text));
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel =
                    new NotificationChannel(
                            CHANNEL_ID, "lfhai worker", NotificationManager.IMPORTANCE_LOW);
            NotificationManager manager =
                    (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            manager.createNotificationChannel(channel);
        }
    }

    private Notification buildNotification(String text) {
        PendingIntent pending =
                PendingIntent.getActivity(
                        this,
                        0,
                        new Intent(this, MainActivity.class),
                        PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }
        return builder.setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentTitle("lfhai node")
                .setContentText(text)
                .setContentIntent(pending)
                .setOngoing(true)
                .build();
    }
}
