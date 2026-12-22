package com.nothing.airshare

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import java.io.File
import java.util.UUID

/** One place for the app's settings and the defaults that go with them. */
object Prefs {
    const val NAME = "NothingAirSharePrefs"
    const val KEY_PIN = "pref_security_pin"
    const val KEY_CLIP_SYNC = "pref_clipboard_sync"
    const val KEY_FIND_PHONE = "pref_find_phone"
    const val KEY_DND_SYNC = "pref_dnd_sync"
    const val KEY_REMOTE_INPUT = "pref_remote_input"
    const val KEY_MAC_IP = "mac_ip"
    const val KEY_MAC_PORT = "mac_port"
    const val KEY_LOCAL_PORT = "local_port"
    const val KEY_TEXT_SIZE = "pref_text_size"
    const val KEY_EASY_FONT = "pref_easy_font"
    const val KEY_THEME = "pref_theme"
    private const val KEY_OLD_FONT_SIZE = "pref_font_size"  // small/medium/large, before v2.12
    private const val KEY_DEVICE_ID = "device_id"

    /** The Mac serves the session and file transfers on this port; the phone's own
     *  file server uses it too. (Both moved off 53317, LocalSend's port, in v2.12.) */
    const val MAC_PORT = 53340
    /** Defaults before v2.12: 53318 (command port), then 53317 (LocalSend's port). */
    private val OLD_DEFAULT_PORTS = setOf(53317, 53318)
    /** `adb reverse tcp:53319 tcp:<Mac port>` makes the Mac reachable on localhost. */
    const val ADB_TUNNEL_PORT = 53319
    const val MAX_PIN_LENGTH = 64

    fun of(ctx: Context): SharedPreferences = ctx.getSharedPreferences(NAME, Context.MODE_PRIVATE)

    /** The pairing PIN; empty means "not paired yet" (there is no shared default). */
    fun pin(ctx: Context): String = of(ctx).getString(KEY_PIN, "")?.trim().orEmpty()

    fun clipSync(ctx: Context) = of(ctx).getBoolean(KEY_CLIP_SYNC, true)
    fun dndSync(ctx: Context) = of(ctx).getBoolean(KEY_DND_SYNC, true)
    fun findPhone(ctx: Context) = of(ctx).getBoolean(KEY_FIND_PHONE, true)
    fun localPort(ctx: Context) = of(ctx).getInt(KEY_LOCAL_PORT, MAC_PORT).let { port ->
        if (port in OLD_DEFAULT_PORTS || port !in 1024..65535) MAC_PORT else port
    }

    /** Index into [TextScale.STEPS]; carries over the old three-way Font Size. */
    fun textSizeStep(ctx: Context): Int {
        val prefs = of(ctx)
        val step = if (prefs.contains(KEY_TEXT_SIZE)) {
            prefs.getInt(KEY_TEXT_SIZE, TextScale.DEFAULT_STEP)
        } else when (prefs.getString(KEY_OLD_FONT_SIZE, null)) {
            "small" -> 0
            "large" -> 2
            else -> TextScale.DEFAULT_STEP
        }
        return step.coerceIn(0, TextScale.STEPS.lastIndex)
    }

    fun easyFont(ctx: Context) = of(ctx).getBoolean(KEY_EASY_FONT, false)

    /** Settings → Manual Mac IP, for networks that block discovery. */
    fun manualMac(ctx: Context): Pair<String, Int>? {
        val prefs = of(ctx)
        val ip = prefs.getString(KEY_MAC_IP, "")?.trim().orEmpty()
        if (ip.isEmpty()) return null
        // An old default saved by Settings → Save: the Mac no longer listens there.
        val port = prefs.getInt(KEY_MAC_PORT, MAC_PORT).let { if (it in OLD_DEFAULT_PORTS || it !in 1..65535) MAC_PORT else it }
        return ip to port
    }

    /** Stable per-install id, so the Mac can tell two phones of the same model apart. */
    @Synchronized
    fun deviceId(ctx: Context): String {
        val prefs = of(ctx)
        prefs.getString(KEY_DEVICE_ID, null)?.let { return it }
        return UUID.randomUUID().toString().also { prefs.edit().putString(KEY_DEVICE_ID, it).apply() }
    }

    /**
     * The Mac's ADB bridge runs as the shell user and can't read these prefs, so
     * the Clipboard Sync switch is mirrored as a marker file it can see.
     */
    fun writeClipSyncMarker(ctx: Context) {
        val dir = ctx.getExternalFilesDir(null) ?: return
        val marker = File(dir, ".clip_sync_off")
        try {
            if (clipSync(ctx)) marker.delete() else marker.createNewFile()
        } catch (e: Exception) {
            Log.e("Prefs", "Couldn't update the clipboard-sync marker: ${e.message}")
        }
    }

    /**
     * The install id, readable by the Mac's ADB shell: it compares it with the
     * Wi-Fi session's id to know whether ADB reaches this same phone.
     */
    fun writeDeviceIdMarker(ctx: Context) {
        val dir = ctx.getExternalFilesDir(null) ?: return
        try {
            val file = File(dir, ".device_id")
            val id = deviceId(ctx)
            if (!file.exists() || file.readText() != id) file.writeText(id)
        } catch (e: Exception) {
            Log.e("Prefs", "Couldn't publish the device id: ${e.message}")
        }
    }

    /** Files queued for the Mac (pulled over ADB, or sent over Wi-Fi later). */
    fun outboxDir(ctx: Context): File? = ctx.getExternalFilesDir(null)?.let { File(it, "ToMac") }

    /** Where the Mac drops clipboard payloads over ADB. */
    fun inboxDir(ctx: Context): File? = ctx.getExternalFilesDir(null)?.let { File(it, "inbox") }
}
