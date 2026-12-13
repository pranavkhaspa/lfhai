package com.lfhai.node;

public final class RpcBridge {
    private static boolean tried = false;
    private static boolean loaded = false;

    private RpcBridge() {}

    public static synchronized boolean available() {
        if (!tried) {
            tried = true;
            try {
                System.loadLibrary("lfhai_rpc");
                loaded = true;
            } catch (Throwable t) {
                loaded = false;
            }
        }
        return loaded;
    }

    public static boolean start(String host, int port, int memoryMb) {
        if (!available()) {
            return false;
        }
        try {
            return nativeStart(host, port, memoryMb);
        } catch (Throwable t) {
            return false;
        }
    }

    private static native boolean nativeStart(String host, int port, int memoryMb);
}
