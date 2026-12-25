package com.nothing.airshare

import android.content.Context
import android.net.wifi.WifiManager
import android.os.Build
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log

/**
 * Keeps the phone awake only while there is something to do. (A wake lock and a
 * low-latency Wi-Fi lock used to be held around the clock, so the phone never
 * really slept while the app was running.)
 *
 * A packet from the Mac wakes the phone by itself, but only for an instant;
 * [hold] gives whoever handles it the time to finish.
 */
object Power {
    private const val TAG = "Power"
    /** Safety net: no transfer keeps the phone awake for longer than this. */
    private const val MAX_TRANSFER_MS = 2 * 3_600_000L

    private var app: Context? = null
    private var brief: PowerManager.WakeLock? = null
    private var briefUntil = 0L
    private var steady: PowerManager.WakeLock? = null
    private var lowLatency: WifiManager.WifiLock? = null

    @Synchronized
    fun init(context: Context) {
        if (app != null) return
        app = context.applicationContext
        brief = wakeLock("brief")
        steady = wakeLock("steady")
    }

    private fun wakeLock(name: String): PowerManager.WakeLock? = try {
        app?.getSystemService(PowerManager::class.java)
            ?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "NothingAirShare:$name")
            ?.apply { setReferenceCounted(false) }
    } catch (e: Exception) {
        Log.e(TAG, "No wake lock: ${e.message}")
        null
    }

    private fun wifiLock(mode: Int, name: String): WifiManager.WifiLock? = try {
        (app?.getSystemService(Context.WIFI_SERVICE) as? WifiManager)
            ?.createWifiLock(mode, "NothingAirShare:$name")
            ?.apply { setReferenceCounted(false) }
    } catch (e: Exception) {
        Log.e(TAG, "No Wi-Fi lock: ${e.message}")
        null
    }

    /** Stay awake for the next [ms] milliseconds (a longer hold isn't cut short). */
    @Synchronized
    fun hold(ms: Long) {
        val now = SystemClock.elapsedRealtime()
        briefUntil = maxOf(briefUntil, now + ms)
        try { brief?.acquire(briefUntil - now) } catch (e: Exception) { Log.e(TAG, "hold: ${e.message}") }
    }

    /** Stay awake, with Wi-Fi at full speed, while [block] moves a file. */
    fun <T> duringTransfer(block: () -> T): T {
        val wake = wakeLock("transfer")
        @Suppress("DEPRECATION")
        val wifi = wifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "transfer")
        try {
            try {
                wake?.acquire(MAX_TRANSFER_MS)
                wifi?.acquire()
            } catch (e: Exception) {
                Log.e(TAG, "transfer: ${e.message}")
            }
            return block()
        } finally {
            try { if (wake?.isHeld == true) wake.release() } catch (_: Exception) {}
            try { if (wifi?.isHeld == true) wifi.release() } catch (_: Exception) {}
        }
    }

    /**
     * Never sleep. Only for a Mac app older than v2.13 that is connected over ADB:
     * it restarts its ADB bridge whenever the phone is quiet for 30 seconds, which
     * would cost more than staying awake.
     */
    @Synchronized
    fun stayAwake(on: Boolean) {
        val lock = steady ?: return
        try {
            if (on && !lock.isHeld) @Suppress("WakelockTimeout") lock.acquire()
            else if (!on && lock.isHeld) lock.release()
        } catch (e: Exception) {
            Log.e(TAG, "stayAwake: ${e.message}")
        }
    }

    /** Wi-Fi without power saving, for a smooth pointer while the trackpad is open. */
    @Synchronized
    fun lowLatencyWifi(on: Boolean) {
        try {
            if (on) {
                val lock = lowLatency ?: wifiLock(
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                    else @Suppress("DEPRECATION") WifiManager.WIFI_MODE_FULL_HIGH_PERF, "trackpad").also { lowLatency = it }
                if (lock?.isHeld == false) lock.acquire()
            } else if (lowLatency?.isHeld == true) {
                lowLatency?.release()
            }
        } catch (e: Exception) {
            Log.e(TAG, "lowLatencyWifi: ${e.message}")
        }
    }
}
