package com.lfhai.node;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.Space;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;

/**
 * lfhai node: auto-discovers the hub, contributes RPC memory, shows the live
 * cluster, and chats with the pool. Bold black UI built entirely in code.
 */
public class MainActivity extends Activity {
    // ---- palette -----------------------------------------------------------
    private static final int BG = 0xFF000000;
    private static final int SURFACE = 0xFF0A0A0D;
    private static final int CARD = 0xFF111116;
    private static final int CARD2 = 0xFF181820;
    private static final int BORDER = 0xFF26262E;
    private static final int TEXT = 0xFFF4F4F7;
    private static final int MUTED = 0xFF8A8A93;
    private static final int ACCENT = 0xFFCCFF3C;
    private static final int GREEN = 0xFF3DDC84;
    private static final int RED = 0xFFFF5D6C;

    private static final int MATCH = ViewGroup.LayoutParams.MATCH_PARENT;
    private static final int WRAP = ViewGroup.LayoutParams.WRAP_CONTENT;

    private static final int MEM_MIN = 512;
    private static final int MEM_MAX = 4096;
    private static final int MEM_STEP = 256;
    private static final int MEM_STEPS = (MEM_MAX - MEM_MIN) / MEM_STEP; // 14

    private final Handler handler = new Handler(Looper.getMainLooper());
    private SharedPreferences prefs;

    private LinearLayout root;
    private View statusDot;
    private TextView statusText;
    private TextView heroSub;

    private TextView tabCluster;
    private TextView tabChat;
    private ScrollView clusterScroll;
    private LinearLayout chatLayout;

    private TextView hubName;
    private TextView hubTransport;
    private TextView nodeLine;

    private TextView memValue;
    private TextView memSub;
    private SeekBar memBar;
    private boolean syncingMem = false;

    private TextView nodesHeader;
    private LinearLayout nodesContainer;
    private TextView hubStats;

    private LinearLayout chipsContainer;
    private String modelsSignature = "";
    private final List<String> models = new ArrayList<>();
    private String selectedModel = "";

    private ScrollView messagesScroll;
    private LinearLayout messagesContainer;
    private TextView currentAssistant;

    private volatile boolean streaming = false;
    private volatile boolean streamGotData = false;
    private boolean chatOpen = false;

    private final int colorBg = BG;

    private final Runnable localTick =
            new Runnable() {
                @Override
                public void run() {
                    refreshLocal();
                    handler.postDelayed(this, 1200);
                }
            };

    private final Runnable clusterTick =
            new Runnable() {
                @Override
                public void run() {
                    refreshClusterAsync();
                    handler.postDelayed(this, 5000);
                }
            };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(WorkerService.PREFS, Context.MODE_PRIVATE);

        Window window = getWindow();
        window.setStatusBarColor(Color.BLACK);
        window.setNavigationBarColor(Color.BLACK);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            window.getDecorView()
                    .setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR); // will invert below
            window.getDecorView().setSystemUiVisibility(0);
        }

        setContentView(buildUi());

        requestNotificationPermission();
        requestBatteryExemption();
        WatchdogReceiver.schedule(this);
        startWorker(false);

        showTab(false);
        handler.post(localTick);
        handler.post(clusterTick);
    }

    // ================================================================ helpers

    private int dp(float v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable rounded(int fill, float radiusDp) {
        return rounded(fill, radiusDp, 0, 0);
    }

    private GradientDrawable rounded(int fill, float radiusDp, int stroke, float strokeDp) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(fill);
        g.setCornerRadius(dp(radiusDp));
        if (strokeDp > 0) {
            g.setStroke(dp(strokeDp), stroke);
        }
        return g;
    }

    private Drawable ripple(Drawable content) {
        return new RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), content, null);
    }

    private TextView tv(String text, float sp, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(text);
        t.setTextSize(sp);
        t.setTextColor(color);
        t.setTypeface(
                Typeface.create(
                        bold ? "sans-serif-black" : "sans-serif-medium",
                        bold ? Typeface.BOLD : Typeface.NORMAL));
        return t;
    }

    private TextView label(String text) {
        TextView t = tv(text, 11f, MUTED, false);
        t.setLetterSpacing(0.14f);
        t.setPadding(0, 0, 0, dp(10));
        return t;
    }

    private LinearLayout card() {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setPadding(dp(18), dp(16), dp(18), dp(16));
        c.setBackground(rounded(CARD, 20, BORDER, 1));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(MATCH, WRAP);
        lp.setMargins(0, 0, 0, dp(14));
        c.setLayoutParams(lp);
        return c;
    }

    private View dot(int color, float sizeDp) {
        View v = new View(this);
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.OVAL);
        g.setColor(color);
        v.setBackground(g);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(sizeDp), dp(sizeDp));
        v.setLayoutParams(lp);
        return v;
    }

    private TextView pillButton(String text, boolean filled) {
        TextView b = tv(text, 13f, filled ? Color.BLACK : TEXT, true);
        b.setGravity(Gravity.CENTER);
        b.setPadding(dp(18), dp(10), dp(18), dp(10));
        b.setBackground(
                ripple(
                        filled
                                ? rounded(ACCENT, 22)
                                : rounded(CARD2, 22, BORDER, 1)));
        return b;
    }

    // ================================================================ UI build

    private View buildUi() {
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(colorBg);
        root.setPadding(dp(20), dp(14), dp(20), dp(10));

        root.addView(buildHeader());
        root.addView(buildTabs());

        FrameLayout content = new FrameLayout(this);
        LinearLayout.LayoutParams clp =
                new LinearLayout.LayoutParams(MATCH, 0);
        clp.weight = 1f;
        content.setLayoutParams(clp);

        clusterScroll = new ScrollView(this);
        clusterScroll.setLayoutParams(new FrameLayout.LayoutParams(MATCH, MATCH));
        clusterScroll.setClipToPadding(false);
        clusterScroll.addView(buildCluster(), new FrameLayout.LayoutParams(MATCH, WRAP));

        chatLayout = buildChat();
        chatLayout.setLayoutParams(new FrameLayout.LayoutParams(MATCH, MATCH));

        content.addView(clusterScroll);
        content.addView(chatLayout);
        root.addView(content);
        return root;
    }

    private View buildHeader() {
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);

        LinearLayout titles = new LinearLayout(this);
        titles.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams tlp = new LinearLayout.LayoutParams(0, WRAP);
        tlp.weight = 1f;
        titles.setLayoutParams(tlp);

        LinearLayout word = new LinearLayout(this);
        word.setOrientation(LinearLayout.HORIZONTAL);
        word.setGravity(Gravity.BOTTOM);
        TextView brand = tv("lfhai", 30f, TEXT, true);
        brand.setLetterSpacing(-0.02f);
        TextView node = tv("node", 30f, ACCENT, true);
        node.setPadding(dp(6), 0, 0, dp(2));
        word.addView(brand);
        word.addView(node);
        titles.addView(word);

        heroSub = tv("auto-connecting…", 12f, MUTED, false);
        heroSub.setPadding(0, dp(2), 0, 0);
        titles.addView(heroSub);
        header.addView(titles);

        LinearLayout pill = new LinearLayout(this);
        pill.setOrientation(LinearLayout.HORIZONTAL);
        pill.setGravity(Gravity.CENTER_VERTICAL);
        pill.setPadding(dp(12), dp(8), dp(14), dp(8));
        pill.setBackground(rounded(CARD2, 20, BORDER, 1));
        statusDot = dot(ACCENT, 9);
        statusText = tv("SEARCHING", 11f, TEXT, true);
        statusText.setLetterSpacing(0.12f);
        statusText.setPadding(dp(8), 0, 0, 0);
        pill.addView(statusDot);
        pill.addView(statusText);
        header.addView(pill);

        return header;
    }

    private View buildTabs() {
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setPadding(dp(5), dp(5), dp(5), dp(5));
        bar.setBackground(rounded(CARD, 18, BORDER, 1));
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(MATCH, WRAP);
        blp.setMargins(0, dp(16), 0, dp(6));
        bar.setLayoutParams(blp);

        tabCluster = tabLabel("CLUSTER");
        tabChat = tabLabel("CHAT");
        LinearLayout.LayoutParams t1 = new LinearLayout.LayoutParams(0, WRAP);
        t1.weight = 1f;
        LinearLayout.LayoutParams t2 = new LinearLayout.LayoutParams(0, WRAP);
        t2.weight = 1f;
        tabCluster.setLayoutParams(t1);
        tabChat.setLayoutParams(t2);
        tabCluster.setOnClickListener(v -> showTab(false));
        tabChat.setOnClickListener(v -> showTab(true));
        bar.addView(tabCluster);
        bar.addView(tabChat);
        return bar;
    }

    private TextView tabLabel(String text) {
        TextView t = tv(text, 13f, MUTED, true);
        t.setGravity(Gravity.CENTER);
        t.setLetterSpacing(0.1f);
        t.setPadding(0, dp(11), 0, dp(11));
        return t;
    }

    private void showTab(boolean chat) {
        chatOpen = chat;
        clusterScroll.setVisibility(chat ? View.GONE : View.VISIBLE);
        chatLayout.setVisibility(chat ? View.VISIBLE : View.GONE);
        tabCluster.setBackground(chat ? null : rounded(ACCENT, 14));
        tabCluster.setTextColor(chat ? MUTED : Color.BLACK);
        tabChat.setBackground(chat ? rounded(ACCENT, 14) : null);
        tabChat.setTextColor(chat ? Color.BLACK : MUTED);
    }

    // ---------------------------------------------------------- cluster tab

    private View buildCluster() {
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(0, dp(10), 0, dp(10));

        // connection card
        LinearLayout conn = card();
        conn.addView(label("CONNECTION"));
        hubName = tv("Searching for hub…", 24f, TEXT, true);
        conn.addView(hubName);
        hubTransport = tv("", 12f, ACCENT, false);
        hubTransport.setPadding(0, dp(2), 0, dp(4));
        conn.addView(hubTransport);
        nodeLine = tv("", 12f, MUTED, false);
        conn.addView(nodeLine);
        LinearLayout rescanRow = new LinearLayout(this);
        rescanRow.setOrientation(LinearLayout.HORIZONTAL);
        rescanRow.setPadding(0, dp(14), 0, 0);
        TextView rescan = pillButton("RESCAN", false);
        rescan.setOnClickListener(v -> startWorker(true));
        rescanRow.addView(rescan);
        conn.addView(rescanRow);
        col.addView(conn);

        // contribution card
        LinearLayout contrib = card();
        contrib.addView(label("YOUR CONTRIBUTION"));
        LinearLayout valRow = new LinearLayout(this);
        valRow.setOrientation(LinearLayout.HORIZONTAL);
        valRow.setGravity(Gravity.BOTTOM);
        memValue = tv("0", 30f, ACCENT, true);
        memSub = tv("", 12f, MUTED, false);
        memSub.setPadding(dp(8), 0, 0, dp(5));
        valRow.addView(memValue);
        valRow.addView(memSub);
        contrib.addView(valRow);

        memBar = new SeekBar(this);
        memBar.setMax(MEM_STEPS);
        memBar.setProgressTintList(ColorStateList.valueOf(ACCENT));
        memBar.setThumbTintList(ColorStateList.valueOf(ACCENT));
        memBar.setPadding(dp(2), dp(8), dp(2), dp(8));
        memBar.setOnSeekBarChangeListener(
                new SeekBar.OnSeekBarChangeListener() {
                    @Override
                    public void onProgressChanged(SeekBar bar, int progress, boolean fromUser) {
                        renderMem(memFromProgress(progress));
                    }

                    @Override
                    public void onStartTrackingTouch(SeekBar bar) {
                        syncingMem = true;
                    }

                    @Override
                    public void onStopTrackingTouch(SeekBar bar) {
                        syncingMem = false;
                        saveMem(memFromProgress(bar.getProgress()));
                    }
                });
        contrib.addView(memBar);

        LinearLayout presets = new LinearLayout(this);
        presets.setOrientation(LinearLayout.HORIZONTAL);
        presets.setPadding(0, dp(6), 0, 0);
        int[] values = {1024, 2048, 3072, 4096};
        for (final int value : values) {
            TextView chip = pillButton(((value / 1024)) + " GB", false);
            LinearLayout.LayoutParams cl =
                    new LinearLayout.LayoutParams(0, WRAP);
            cl.weight = 1f;
            cl.setMargins(dp(4), 0, dp(4), 0);
            chip.setLayoutParams(cl);
            chip.setOnClickListener(
                    v -> {
                        memBar.setProgress(progressFromMem(value));
                        renderMem(value);
                        saveMem(value);
                    });
            presets.addView(chip);
        }
        contrib.addView(presets);
        col.addView(contrib);

        // cluster card
        LinearLayout cluster = card();
        nodesHeader = label("CLUSTER");
        cluster.addView(nodesHeader);
        nodesContainer = new LinearLayout(this);
        nodesContainer.setOrientation(LinearLayout.VERTICAL);
        cluster.addView(nodesContainer);
        col.addView(cluster);

        // hub card
        LinearLayout hub = card();
        hub.addView(label("HUB"));
        hubStats = tv("", 13f, TEXT, false);
        hubStats.setLineSpacing(dp(4), 1f);
        hub.addView(hubStats);
        col.addView(hub);

        return col;
    }

    private int memFromProgress(int progress) {
        return MEM_MIN + progress * MEM_STEP;
    }

    private int progressFromMem(int mb) {
        int p = (mb - MEM_MIN) / MEM_STEP;
        return Math.max(0, Math.min(MEM_STEPS, p));
    }

    private void renderMem(int mb) {
        memValue.setText(gb(mb * 1024L * 1024L));
        memSub.setText("· " + mb + " MB shared");
    }

    private void saveMem(int mb) {
        int value = WorkerService.clampRpcMemoryMb(mb);
        prefs.edit().putInt(WorkerService.KEY_RPC_MEMORY, value).apply();
        startWorker(true);
    }

    // ------------------------------------------------------------- chat tab

    private LinearLayout buildChat() {
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(0, dp(10), 0, 0);

        chipsContainer = new LinearLayout(this);
        chipsContainer.setOrientation(LinearLayout.HORIZONTAL);
        chipsContainer.setPadding(0, 0, 0, 0);
        HorizontalScrollView chipsScroll = new HorizontalScrollView(this);
        chipsScroll.setHorizontalScrollBarEnabled(false);
        chipsScroll.addView(chipsContainer, new FrameLayout.LayoutParams(WRAP, WRAP));
        LinearLayout.LayoutParams cslp = new LinearLayout.LayoutParams(MATCH, WRAP);
        cslp.setMargins(0, 0, 0, dp(10));
        chipsScroll.setLayoutParams(cslp);
        col.addView(chipsScroll);

        messagesScroll = new ScrollView(this);
        LinearLayout.LayoutParams mlp = new LinearLayout.LayoutParams(MATCH, 0);
        mlp.weight = 1f;
        messagesScroll.setLayoutParams(mlp);
        messagesContainer = new LinearLayout(this);
        messagesContainer.setOrientation(LinearLayout.VERTICAL);
        messagesContainer.setPadding(0, dp(6), 0, dp(12));
        messagesScroll.addView(messagesContainer, new FrameLayout.LayoutParams(MATCH, WRAP));
        messagesScroll.setOnScrollChangeListener(
                (v, sx, sy, ox, oy) -> showTab(true));
        col.addView(messagesScroll);

        LinearLayout inputBar = new LinearLayout(this);
        inputBar.setOrientation(LinearLayout.HORIZONTAL);
        inputBar.setGravity(Gravity.BOTTOM);
        inputBar.setPadding(0, dp(8), 0, dp(4));

        final EditText input = new EditText(this);
        input.setHint("Message the cluster…");
        input.setHintTextColor(MUTED);
        input.setTextColor(TEXT);
        input.setTextSize(15f);
        input.setBackground(rounded(CARD2, 24, BORDER, 1));
        input.setPadding(dp(18), dp(12), dp(18), dp(12));
        input.setInputType(
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE
                        | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        input.setMaxLines(4);
        input.setTypeface(Typeface.create("sans-serif", Typeface.NORMAL));
        LinearLayout.LayoutParams ilp = new LinearLayout.LayoutParams(0, WRAP);
        ilp.weight = 1f;
        ilp.setMargins(0, 0, dp(10), 0);
        input.setLayoutParams(ilp);
        inputBar.addView(input);

        TextView send = tv("→", 24f, Color.BLACK, true);
        send.setGravity(Gravity.CENTER);
        send.setBackground(ripple(rounded(ACCENT, 26)));
        LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(dp(52), dp(52));
        send.setLayoutParams(slp);
        send.setOnClickListener(v -> {
            String text = input.getText().toString().trim();
            if (!text.isEmpty()) {
                input.setText("");
                sendMessage(text);
            }
        });
        inputBar.addView(send);
        col.addView(inputBar);

        return col;
    }

    // ============================================================ local status

    private void refreshLocal() {
        String status = prefs.getString(WorkerService.KEY_STATUS, "Starting…");
        String controller = prefs.getString(WorkerService.KEY_CONTROLLER, "");
        String transport = prefs.getString(WorkerService.KEY_TRANSPORT, "");
        String hub = prefs.getString(WorkerService.KEY_HUB_NAME, "");

        boolean online = controller != null && !controller.isEmpty()
                && status != null && status.startsWith("Online");
        boolean searching = status != null
                && (status.toLowerCase(Locale.US).contains("search")
                        || status.toLowerCase(Locale.US).contains("pairing")
                        || status.toLowerCase(Locale.US).contains("recover"));

        statusDot.setBackground(oval(online ? GREEN : (searching ? ACCENT : RED)));
        statusText.setText(online ? "ONLINE" : (searching ? "SEARCHING" : "OFFLINE"));
        statusText.setTextColor(online ? GREEN : (searching ? ACCENT : RED));

        updateHubName(hub, controller, transport);
        if (online) {
            heroSub.setText("connected · " + (transport.isEmpty() ? "network" : transport));
        } else {
            heroSub.setText("finding your hub automatically…");
        }

        int mem = prefs.getInt(WorkerService.KEY_RPC_MEMORY, WorkerService.defaultRpcMemoryMb(this));
        if (!syncingMem && memBar.getProgress() != progressFromMem(mem)) {
            memBar.setProgress(progressFromMem(mem));
        }
        renderMem(WorkerService.clampRpcMemoryMb(mem));
    }

    private void updateHubName(String hub, String controller, String transport) {
        if (hub == null || hub.isEmpty()) {
            hubName.setText(controller != null && !controller.isEmpty() ? "hub" : "Searching for hub…");
        } else {
            hubName.setText(hub);
        }
        String addr = controller == null ? "" : controller.replace("http://", "").replace("https://", "");
        hubTransport.setText((transport == null || transport.isEmpty() ? "auto" : transport)
                + (addr.isEmpty() ? "" : "  ·  " + addr));
        nodeLine.setText("this phone contributes to the pool");
    }

    private GradientDrawable oval(int color) {
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.OVAL);
        g.setColor(color);
        return g;
    }

    // ================================================================ cluster

    private String controllerBase() {
        String c = prefs.getString(WorkerService.KEY_CONTROLLER, "");
        return c == null ? "" : c;
    }

    private void refreshClusterAsync() {
        final String base = controllerBase();
        if (base.isEmpty()) {
            nodesHeader.setText("CLUSTER");
            hubStats.setText("Waiting for the hub…");
            return;
        }
        new Thread(
                        () -> {
                            String nodes = Net.httpGet(base + "/api/v1/nodes", 4000, 6000);
                            String hub = Net.httpGet(base + "/api/v1/hub", 4000, 6000);
                            String agent = Net.httpGet(Net.gatewayBase(base) + "/v1/models", 3000, 5000);
                            if (agent == null) {
                                agent = Net.httpGet(base + "/v1/models", 3000, 5000);
                            }
                            final String fNodes = nodes;
                            final String fHub = hub;
                            final String fAgent = agent;
                            runOnUiThread(() -> applyCluster(fHub, fNodes, fAgent));
                        })
                .start();
    }

    private void applyCluster(String hub, String nodes, String agent) {
        if (nodes == null) {
            hubStats.setText("Controller unreachable — retrying…");
            return;
        }
        try {
            JSONArray array = new JSONArray(nodes);
            LinkedHashMap<String, JSONObject> reps = new LinkedHashMap<>();
            LinkedHashMap<String, Boolean> groupOnline = new LinkedHashMap<>();
            LinkedHashMap<String, Integer> groupRpc = new LinkedHashMap<>();
            for (int i = 0; i < array.length(); i++) {
                JSONObject node = array.getJSONObject(i);
                String host = node.optString("hostname", "node");
                boolean on = "online".equals(node.optString("status"));
                JSONObject res = node.optJSONObject("resources");
                int r = rpcMemory(node.optJSONObject("capabilities"));
                if (!reps.containsKey(host)) {
                    reps.put(host, res);
                    groupOnline.put(host, on);
                    groupRpc.put(host, r);
                } else {
                    groupOnline.put(host, groupOnline.get(host) || on);
                    groupRpc.put(host, groupRpc.get(host) + r);
                    JSONObject cur = reps.get(host);
                    boolean curGpu = cur != null && cur.optJSONObject("gpu") != null;
                    if (res != null && res.optJSONObject("gpu") != null && !curGpu) {
                        reps.put(host, res);
                    }
                }
            }
            int online = 0;
            for (Boolean b : groupOnline.values()) {
                if (b) {
                    online++;
                }
            }
            nodesContainer.removeAllViews();
            for (String host : reps.keySet()) {
                nodesContainer.addView(
                        nodeCard(host, groupOnline.get(host), reps.get(host), groupRpc.get(host)));
            }
            nodesHeader.setText("CLUSTER  ·  " + online + "/" + reps.size() + " ONLINE");
        } catch (Exception e) {
            nodesHeader.setText("CLUSTER");
        }

        if (hub != null) {
            try {
                JSONObject h = new JSONObject(hub);
                prefs.edit().putString(WorkerService.KEY_HUB_NAME, h.optString("hostname", "")).apply();
                hubStats.setText(
                        "host      " + h.optString("hostname", "?") + "\n"
                                + "cpu       " + Math.round(h.optDouble("cpu_usage_pct")) + " %   ·   "
                                + h.optInt("cores") + " cores\n"
                                + "memory    " + gb(h.optLong("memory_used_bytes")) + " / "
                                + gb(h.optLong("memory_total_bytes")) + "\n"
                                + "disk free " + gb(h.optLong("disk_free_bytes")));
            } catch (Exception ignored) {
            }
        }

        if (agent != null) {
            buildModelChips(agent);
        }
    }

    private View nodeCard(String host, boolean on, JSONObject res, int rpc) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setPadding(dp(14), dp(12), dp(14), dp(12));
        c.setBackground(rounded(CARD2, 14, on ? BORDER : 0x33FF5D6C, 1));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(MATCH, WRAP);
        lp.setMargins(0, dp(8), 0, 0);
        c.setLayoutParams(lp);

        String ip = res != null ? res.optString("ip", "") : "";
        int cores = res != null ? res.optInt("cores") : 0;
        long total = res != null ? res.optLong("memory_total_bytes") : 0;
        long avail = res != null ? res.optLong("memory_available_bytes") : 0;

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        View d = dot(on ? GREEN : RED, 9);
        d.setPadding(0, 0, dp(8), 0);
        LinearLayout.LayoutParams dlp = new LinearLayout.LayoutParams(dp(9), dp(9));
        dlp.setMargins(0, 0, dp(8), 0);
        d.setLayoutParams(dlp);
        row.addView(d);
        TextView name = tv(host, 16f, TEXT, true);
        LinearLayout.LayoutParams nlp = new LinearLayout.LayoutParams(0, WRAP);
        nlp.weight = 1f;
        name.setLayoutParams(nlp);
        row.addView(name);
        TextView st = tv(on ? "ONLINE" : "OFFLINE", 11f, on ? GREEN : RED, true);
        st.setLetterSpacing(0.1f);
        row.addView(st);
        c.addView(row);

        TextView meta = tv(
                (ip.isEmpty() ? "" : ip + "  ·  ") + transportOf(ip), 11f, MUTED, false);
        meta.setPadding(0, dp(4), 0, dp(6));
        c.addView(meta);

        StringBuilder stats = new StringBuilder();
        stats.append(cores).append(" cores   ·   RAM ").append(gb(avail)).append(" free / ").append(gb(total));
        if (rpc > 0) {
            stats.append("\nRPC ").append(rpc).append(" MB");
        }
        JSONObject gpu = res != null ? res.optJSONObject("gpu") : null;
        if (gpu != null) {
            String gm = gpu.optString("model", "");
            if (!gm.isEmpty()) {
                stats.append("   ·   GPU ").append(gm);
                long vram = gpu.optLong("vram_total_bytes");
                if (vram > 0) {
                    stats.append(" (").append(gb(vram)).append(")");
                }
            }
        }
        TextView statsView = tv(stats.toString(), 12f, TEXT, false);
        statsView.setLineSpacing(dp(3), 1f);
        c.addView(statsView);

        return c;
    }

    private int rpcMemory(JSONObject caps) {
        if (caps == null) {
            return 0;
        }
        int total = 0;
        JSONArray eps = caps.optJSONArray("rpc_endpoints");
        if (eps != null) {
            for (int i = 0; i < eps.length(); i++) {
                total += eps.optJSONObject(i).optInt("memory_mb");
            }
        }
        if (total == 0) {
            total = caps.optInt("rpc_memory_mb");
        }
        return total;
    }

    private String transportOf(String ip) {
        if (ip == null) {
            return "";
        }
        if (ip.startsWith("100.")) {
            return "Tailscale";
        }
        if (ip.startsWith("10.42.")) {
            return "Hub Wi-Fi";
        }
        if (ip.startsWith("192.168.") || ip.startsWith("10.") || ip.startsWith("172.")) {
            return "Wi-Fi";
        }
        return "network";
    }

    private void buildModelChips(String agent) {
        List<String> ids = new ArrayList<>();
        try {
            JSONArray data = new JSONObject(agent).optJSONArray("data");
            if (data != null) {
                for (int i = 0; i < data.length(); i++) {
                    String id = data.getJSONObject(i).optString("id", "");
                    if (!id.isEmpty()) {
                        ids.add(id);
                    }
                }
            }
        } catch (Exception ignored) {
        }
        String signature = String.join("|", ids);
        if (signature.equals(modelsSignature)) {
            return;
        }
        modelsSignature = signature;
        models.clear();
        models.addAll(ids);
        if (selectedModel.isEmpty() || !models.contains(selectedModel)) {
            selectedModel = models.isEmpty() ? "" : models.get(0);
        }
        chipsContainer.removeAllViews();
        for (final String id : models) {
            chipsContainer.addView(modelChip(id));
        }
        if (chatOpen && currentAssistant == null && !models.isEmpty()
                && messagesContainer.getChildCount() == 0) {
            addAssistant(null, "Ready. Pick a model and ask anything.");
        }
    }

    private TextView modelChip(final String id) {
        boolean active = id.equals(selectedModel);
        TextView chip = tv(id, 12f, active ? Color.BLACK : TEXT, true);
        chip.setPadding(dp(14), dp(9), dp(14), dp(9));
        chip.setBackground(ripple(active ? rounded(ACCENT, 16) : rounded(CARD2, 16, BORDER, 1)));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(WRAP, WRAP);
        lp.setMargins(0, 0, dp(8), 0);
        chip.setLayoutParams(lp);
        chip.setOnClickListener(
                v -> {
                    selectedModel = id;
                    chipsContainer.removeAllViews();
                    for (String each : models) {
                        chipsContainer.addView(modelChip(each));
                    }
                });
        return chip;
    }

    // ================================================================== chat

    private void addUser(final String text) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.RIGHT);
        LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(MATCH, WRAP);
        rlp.setMargins(0, dp(6), 0, dp(2));
        row.setLayoutParams(rlp);
        TextView b = tv(text, 15f, Color.BLACK, false);
        b.setPadding(dp(16), dp(12), dp(16), dp(12));
        b.setBackground(rounded(ACCENT, 18));
        b.setMaxWidth((int) (getResources().getDisplayMetrics().widthPixels * 0.82));
        row.addView(b);
        messagesContainer.addView(row);
        scrollChat();
    }

    private TextView addAssistant(String model, String text) {
        if (model != null && !model.isEmpty()) {
            TextView tag = tv(model, 11f, MUTED, false);
            tag.setPadding(dp(6), dp(10), 0, dp(2));
            messagesContainer.addView(tag);
        }
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.LEFT);
        LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(MATCH, WRAP);
        rlp.setMargins(0, dp(2), 0, dp(6));
        row.setLayoutParams(rlp);
        TextView b = tv(text, 15f, TEXT, false);
        b.setPadding(dp(16), dp(12), dp(16), dp(12));
        b.setBackground(rounded(CARD2, 18, BORDER, 1));
        b.setMaxWidth((int) (getResources().getDisplayMetrics().widthPixels * 0.86));
        b.setTextIsSelectable(true);
        b.setLineSpacing(dp(2), 1f);
        row.addView(b);
        messagesContainer.addView(row);
        scrollChat();
        return b;
    }

    private void scrollChat() {
        messagesScroll.post(() -> messagesScroll.fullScroll(View.FOCUS_DOWN));
    }

    private void sendMessage(String prompt) {
        if (streaming) {
            return;
        }
        String base = controllerBase();
        if (base.isEmpty()) {
            addAssistant(null, "Not connected to a hub yet. Finding it…");
            return;
        }
        String model = selectedModel;
        if (model.isEmpty()) {
            addAssistant(null, "No model available on the pool yet.");
            return;
        }
        addUser(prompt);
        currentAssistant = addAssistant(model, "…");
        streaming = true;

        final String sendModel = model;
        final String gateway = Net.gatewayBase(base);
        final String controller = base;
        new Thread(
                        () -> {
                            streamGotData = false;
                            boolean ok = false;
                            for (int attempt = 0; attempt < 4 && !ok && !streamGotData; attempt++) {
                                if (attempt > 0) {
                                    try {
                                        Thread.sleep(500L * attempt);
                                    } catch (InterruptedException ie) {
                                        break;
                                    }
                                }
                                ok = streamChat(gateway, sendModel, prompt);
                                if (!ok && !streamGotData) {
                                    ok = streamChat(controller, sendModel, prompt);
                                }
                            }
                            final boolean reached = ok || streamGotData;
                            if (!reached && currentAssistant != null) {
                                runOnUiThread(
                                        () -> currentAssistant.setText(
                                                "Couldn't reach the cluster after retrying. Check your connection and try again."));
                            }
                            runOnUiThread(() -> streaming = false);
                        })
                .start();
    }

    private boolean streamChat(String base, String model, String prompt) {
        HttpURLConnection conn = null;
        try {
            JSONObject body = new JSONObject();
            body.put("model", model);
            JSONArray messages = new JSONArray();
            messages.put(new JSONObject().put("role", "user").put("content", prompt));
            body.put("messages", messages);
            body.put("stream", true);
            body.put("temperature", 0.7);
            body.put("max_tokens", 2048);

            byte[] payload = body.toString().getBytes("UTF-8");
            conn = (HttpURLConnection) new URL(base + "/v1/chat/completions").openConnection();
            conn.setConnectTimeout(12000);
            conn.setReadTimeout(300000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("Connection", "close");
            conn.setFixedLengthStreamingMode(payload.length);
            OutputStream out = conn.getOutputStream();
            out.write(payload);
            out.flush();
            out.close();

            int code = conn.getResponseCode();
            if (code != 200) {
                String detail = readAll(conn.getErrorStream());
                String message = extractError(detail, code);
                appendAssistant(message);
                return true;
            }
            currentAssistant.setText("");
            BufferedReader reader = new BufferedReader(new InputStreamReader(conn.getInputStream(), "UTF-8"));
            String line;
            boolean saw = false;
            while ((line = reader.readLine()) != null) {
                if (!line.startsWith("data:")) {
                    continue;
                }
                String data = line.substring(5).trim();
                if (data.isEmpty()) {
                    continue;
                }
                if ("[DONE]".equals(data)) {
                    break;
                }
                saw = true;
                String delta = extractDelta(data);
                if (!delta.isEmpty()) {
                    appendAssistant(delta);
                    streamGotData = true;
                }
            }
            reader.close();
            if (!saw) {
                appendAssistant("(no response)");
            }
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private void appendAssistant(String text) {
        if (text == null || text.isEmpty()) {
            return;
        }
        runOnUiThread(
                () -> {
                    if (currentAssistant != null) {
                        currentAssistant.append(text);
                        scrollChat();
                    }
                });
    }

    private String extractDelta(String data) {
        try {
            JSONObject obj = new JSONObject(data);
            JSONArray choices = obj.optJSONArray("choices");
            if (choices != null && choices.length() > 0) {
                JSONObject choice = choices.getJSONObject(0);
                JSONObject delta = choice.optJSONObject("delta");
                if (delta != null) {
                    return delta.optString("content", "");
                }
                JSONObject message = choice.optJSONObject("message");
                if (message != null) {
                    return message.optString("content", "");
                }
            }
        } catch (Exception ignored) {
        }
        return "";
    }

    private String extractError(String body, int code) {
        if (body != null) {
            try {
                JSONObject obj = new JSONObject(body);
                String detail = obj.optString("detail", "");
                if (!detail.isEmpty()) {
                    return detail;
                }
                JSONObject err = obj.optJSONObject("error");
                if (err != null) {
                    String m = err.optString("message", "");
                    if (!m.isEmpty()) {
                        return m;
                    }
                }
            } catch (Exception ignored) {
            }
        }
        return "request failed (HTTP " + code + ")";
    }

    private String readAll(InputStream in) {
        if (in == null) {
            return "";
        }
        try {
            BufferedReader r = new BufferedReader(new InputStreamReader(in, "UTF-8"));
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = r.readLine()) != null) {
                sb.append(line);
            }
            r.close();
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    private String gb(long bytes) {
        if (bytes <= 0) {
            return "0G";
        }
        return String.format(Locale.US, "%.1fG", bytes / 1073741824.0);
    }

    // ============================================================ permissions

    private void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                        != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
    }

    private void requestBatteryExemption() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (power != null && !power.isIgnoringBatteryOptimizations(getPackageName())) {
                try {
                    Intent intent = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
                    intent.setData(Uri.parse("package:" + getPackageName()));
                    startActivity(intent);
                } catch (Exception ignored) {
                }
            }
        }
    }

    private void startWorker(boolean restart) {
        Intent intent = new Intent(this, WorkerService.class);
        if (restart) {
            intent.putExtra("restart", true);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(intent);
        } else {
            startService(intent);
        }
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(localTick);
        handler.removeCallbacks(clusterTick);
        super.onDestroy();
    }
}
