package com.lfhai.node;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.RouteInfo;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.URL;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

public final class Net {
    private Net() {}

    /** Known tailnet hub addresses, tried first so a phone on Tailscale joins instantly. */
    private static final String[] TAILNET_HUBS = {"100.99.209.70", "100.118.76.17"};

    /** A discovered hub: base URL plus the transport we reached it over. */
    public static final class Hub {
        public final String host;
        public final String base;
        public final String transport;

        Hub(String host, String transport) {
            this.host = host;
            this.base = "http://" + host + ":8001";
            this.transport = transport;
        }
    }

    private static String transport(String host) {
        if ("127.0.0.1".equals(host)) {
            return "USB";
        }
        if (host.startsWith("100.")) {
            return "Tailscale";
        }
        if (host.startsWith("10.42.")) {
            return "Hub Wi-Fi";
        }
        return "Wi-Fi";
    }

    private static boolean probeController(String host) {
        String body = httpGet("http://" + host + ":8001/health", 700, 1000);
        return body != null && body.contains("controller") && body.contains("ok");
    }

    /**
     * Locate a hub with no user input. Network paths come first so the phone
     * keeps working after USB is unplugged: known tailnet hubs → hub AP →
     * active gateway → parallel scan of the local Wi-Fi /24. The USB bridge
     * (127.0.0.1) is only a last resort when nothing on the network answers.
     * Blocks for a few seconds; call off the UI thread.
     */
    public static Hub findController(Context context) {
        List<String> quick = new ArrayList<>();
        for (String host : TAILNET_HUBS) {
            quick.add(host);
        }
        quick.add("10.42.0.1");
        String gateway = gatewayIp(context);
        if (!gateway.isEmpty()) {
            quick.add(gateway);
        }
        for (String host : quick) {
            if (probeController(host)) {
                return new Hub(host, transport(host));
            }
        }
        // Scan the active network's /24. Try the default-gateway subnet first,
        // then the Wi-Fi LAN subnet. Interface enumeration is unreliable on
        // phones that run a hotspot (ap0), cellular, and Wi-Fi at once.
        List<String> prefixes = new ArrayList<>();
        addPrefix(prefixes, gateway);
        addPrefix(prefixes, lanIpv4());
        for (String prefix : prefixes) {
            String found = scanSubnet(prefix);
            if (found != null) {
                return new Hub(found, transport(found));
            }
        }
        if (probeController("127.0.0.1")) {
            return new Hub("127.0.0.1", "USB");
        }
        return null;
    }

    private static void addPrefix(List<String> prefixes, String ip) {
        if (ip == null || ip.isEmpty()) {
            return;
        }
        int dot = ip.lastIndexOf('.');
        if (dot <= 0) {
            return;
        }
        String prefix = ip.substring(0, dot + 1);
        if (!prefixes.contains(prefix)) {
            prefixes.add(prefix);
        }
    }

    private static String scanSubnet(final String prefix) {
        ExecutorService pool = Executors.newFixedThreadPool(48);
        final AtomicReference<String> hit = new AtomicReference<>();
        final CountDownLatch done = new CountDownLatch(1);
        for (int i = 1; i <= 254; i++) {
            final String host = prefix + i;
            pool.execute(
                    () -> {
                        if (hit.get() != null) {
                            return;
                        }
                        if (probeController(host) && hit.compareAndSet(null, host)) {
                            done.countDown();
                        }
                    });
        }
        try {
            done.await(4500, TimeUnit.MILLISECONDS);
        } catch (InterruptedException ignored) {
        }
        pool.shutdownNow();
        return hit.get();
    }

    /** True for hotspot/AP/P2P interfaces we should not use as our LAN address. */
    private static boolean isVirtualInterface(NetworkInterface iface) {
        String n = iface.getName();
        if (n == null) {
            return false;
        }
        return n.startsWith("ap") || n.startsWith("swlan") || n.startsWith("p2p")
                || n.startsWith("wlan1") || n.contains("ccmni") || n.startsWith("rmnet");
    }

    /** A LAN IPv4 address (Wi-Fi) that is not the tailnet or the hub AP. */
    public static String lanIpv4() {
        String fallback = null;
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            while (interfaces != null && interfaces.hasMoreElements()) {
                NetworkInterface iface = interfaces.nextElement();
                if (!iface.isUp() || iface.isLoopback() || isVirtualInterface(iface)) {
                    continue;
                }
                Enumeration<InetAddress> addresses = iface.getInetAddresses();
                while (addresses.hasMoreElements()) {
                    InetAddress address = addresses.nextElement();
                    if (!(address instanceof Inet4Address)) {
                        continue;
                    }
                    String ip = address.getHostAddress();
                    if (ip == null || ip.startsWith("100.") || ip.startsWith("127.")
                            || ip.startsWith("10.42.") || ip.startsWith("169.254.")
                            || ip.startsWith("192.0.0.")) {
                        continue;
                    }
                    if (ip.startsWith("192.168.") || ip.startsWith("10.")
                            || ip.startsWith("172.")) {
                        return ip;
                    }
                    if (fallback == null) {
                        fallback = ip;
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return fallback;
    }

    public static String localIp() {
        String hub = "";
        String lan = "";
        String tailscale = "";
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            while (interfaces != null && interfaces.hasMoreElements()) {
                NetworkInterface iface = interfaces.nextElement();
                if (!iface.isUp() || iface.isLoopback() || isVirtualInterface(iface)) {
                    continue;
                }
                Enumeration<InetAddress> addresses = iface.getInetAddresses();
                while (addresses.hasMoreElements()) {
                    InetAddress address = addresses.nextElement();
                    if (!(address instanceof Inet4Address)) {
                        continue;
                    }
                    String ip = address.getHostAddress();
                    if (ip == null || ip.isEmpty() || ip.startsWith("192.0.0.")) {
                        continue;
                    }
                    if (ip.startsWith("10.42.")) {
                        if (hub.isEmpty()) {
                            hub = ip;
                        }
                    } else if (ip.startsWith("100.")) {
                        if (tailscale.isEmpty()) {
                            tailscale = ip;
                        }
                    } else if (lan.isEmpty()) {
                        lan = ip;
                    }
                }
            }
        } catch (Exception ignored) {
        }
        if (!hub.isEmpty()) {
            return hub;
        }
        if (!lan.isEmpty()) {
            return lan;
        }
        if (!tailscale.isEmpty()) {
            return tailscale;
        }
        return "127.0.0.1";
    }

    public static String gatewayIp(Context context) {
        try {
            ConnectivityManager cm =
                    (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) {
                return "";
            }
            Network network = cm.getActiveNetwork();
            if (network == null) {
                return "";
            }
            LinkProperties lp = cm.getLinkProperties(network);
            if (lp == null) {
                return "";
            }
            for (RouteInfo route : lp.getRoutes()) {
                if (route.isDefaultRoute() && route.getGateway() instanceof Inet4Address) {
                    return route.getGateway().getHostAddress();
                }
            }
        } catch (Exception ignored) {
        }
        return "";
    }

    public static List<String> controllerCandidates(Context context, String hint) {
        List<String> out = new ArrayList<>();
        addCandidate(out, normalizeBase(hint));
        addCandidate(out, baseFromHost(gatewayIp(context)));
        addCandidate(out, baseFromHost("10.42.0.1"));
        return out;
    }

    private static void addCandidate(List<String> out, String value) {
        if (value == null || value.isEmpty()) {
            return;
        }
        if (!out.contains(value)) {
            out.add(value);
        }
    }

    private static String baseFromHost(String host) {
        if (host == null || host.isEmpty()) {
            return "";
        }
        return "http://" + host + ":8001";
    }

    public static String normalizeBase(String raw) {
        if (raw == null) {
            return "";
        }
        String s = raw.trim();
        if (s.isEmpty()) {
            return "";
        }
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            s = "http://" + s;
        }
        try {
            URL url = new URL(s);
            int port = url.getPort();
            if (port <= 0) {
                return url.getProtocol() + "://" + url.getHost() + ":8001";
            }
            return url.getProtocol() + "://" + url.getHost() + ":" + port;
        } catch (Exception e) {
            return "";
        }
    }

    public static String httpPost(
            String url, String body, String bearer, int connectMs, int readMs) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setConnectTimeout(connectMs);
            conn.setReadTimeout(readMs);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            if (bearer != null && !bearer.isEmpty()) {
                conn.setRequestProperty("Authorization", "Bearer " + bearer);
            }
            OutputStream out = conn.getOutputStream();
            out.write(body.getBytes("UTF-8"));
            out.flush();
            out.close();
            int code = conn.getResponseCode();
            InputStream in = code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream();
            return readStream(in, code);
        } catch (Exception e) {
            return null;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    public static String httpGet(String url, int connectMs, int readMs) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setConnectTimeout(connectMs);
            conn.setReadTimeout(readMs);
            conn.setRequestMethod("GET");
            int code = conn.getResponseCode();
            InputStream in = code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream();
            return readStream(in, code);
        } catch (Exception e) {
            return null;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /** The gateway listens on port 8000; the controller on the base port (8001). */
    public static String gatewayBase(String controllerBase) {
        if (controllerBase == null || controllerBase.isEmpty()) {
            return "";
        }
        try {
            URL url = new URL(controllerBase);
            return url.getProtocol() + "://" + url.getHost() + ":8000";
        } catch (Exception e) {
            return controllerBase;
        }
    }

    private static String readStream(InputStream in, int code) throws Exception {
        if (in == null) {
            return "{\"status\":" + code + "}";
        }
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        byte[] chunk = new byte[4096];
        int n;
        while ((n = in.read(chunk)) > 0) {
            buffer.write(chunk, 0, n);
        }
        in.close();
        return buffer.toString("UTF-8");
    }
}
