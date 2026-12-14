package com.nothing.airshare

import android.app.NotificationManager
import android.content.Context
import android.os.SystemClock
import android.util.Log

/**
 * Focus / Do Not Disturb between the Mac and the phone. The Mac used to send
 * this over Wi-Fi and the phone only logged it; over ADB the Mac sent a command
 * that doesn't exist. Applying it needs the user to grant "Do Not Disturb access".
 */
object DndSync {
    private const val TAG = "DndSync"
    @Volatile private var appliedFilter = NotificationManager.INTERRUPTION_FILTER_UNKNOWN
    @Volatile private var appliedAt = 0L

    fun hasAccess(ctx: Context): Boolean =
        ctx.getSystemService(NotificationManager::class.java)?.isNotificationPolicyAccessGranted == true

    fun isOn(filter: Int) = filter != NotificationManager.INTERRUPTION_FILTER_ALL &&
        filter != NotificationManager.INTERRUPTION_FILTER_UNKNOWN

    fun currentlyOn(ctx: Context): Boolean =
        isOn(ctx.getSystemService(NotificationManager::class.java)?.currentInterruptionFilter
            ?: NotificationManager.INTERRUPTION_FILTER_UNKNOWN)

    /** Mac Focus changed. "On" uses Priority mode, like the phone's own DND tile. */
    fun applyFromMac(ctx: Context, on: Boolean) {
        if (!Prefs.dndSync(ctx)) return
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        if (!nm.isNotificationPolicyAccessGranted) {
            Log.d(TAG, "Mac Focus ${if (on) "on" else "off"} ignored: no Do Not Disturb access")
            return
        }
        if (isOn(nm.currentInterruptionFilter) == on) return
        val filter = if (on) NotificationManager.INTERRUPTION_FILTER_PRIORITY else NotificationManager.INTERRUPTION_FILTER_ALL
        appliedFilter = filter
        appliedAt = SystemClock.elapsedRealtime()
        try {
            nm.setInterruptionFilter(filter)
        } catch (e: SecurityException) {
            Log.e(TAG, "Couldn't change Do Not Disturb: ${e.message}")
        }
    }

    /** False for a change we just made ourselves (so it isn't echoed to the Mac). */
    fun shouldReport(filter: Int): Boolean =
        !(filter == appliedFilter && SystemClock.elapsedRealtime() - appliedAt < 30_000)
}
