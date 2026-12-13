package com.lfhai.node;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;

public class WatchdogReceiver extends BroadcastReceiver {
    private static final long INTERVAL_MS = 60000;
    private static final long STALE_MS = 120000;

    static void schedule(Context context) {
        AlarmManager alarm = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (alarm == null) {
            return;
        }
        PendingIntent pending =
                PendingIntent.getBroadcast(
                        context,
                        7,
                        new Intent(context, WatchdogReceiver.class),
                        PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        long at = System.currentTimeMillis() + INTERVAL_MS;
        try {
            alarm.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pending);
        } catch (Exception e) {
            try {
                alarm.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pending);
            } catch (Exception ignored) {
            }
        }
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        try {
            SharedPreferences prefs =
                    context.getSharedPreferences(WorkerService.PREFS, Context.MODE_PRIVATE);
            long last = prefs.getLong(WorkerService.KEY_LAST_BEAT, 0);
            boolean paired = !prefs.getString(WorkerService.KEY_NODE_ID, "").isEmpty();
            boolean stale = System.currentTimeMillis() - last > STALE_MS;
            if (!paired || stale) {
                Intent service = new Intent(context, WorkerService.class);
                service.putExtra("restart", true);
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        context.startForegroundService(service);
                    } else {
                        context.startService(service);
                    }
                } catch (Exception e) {
                    try {
                        context.startService(service);
                    } catch (Exception ignored) {
                    }
                }
            }
        } finally {
            schedule(context);
        }
    }
}
