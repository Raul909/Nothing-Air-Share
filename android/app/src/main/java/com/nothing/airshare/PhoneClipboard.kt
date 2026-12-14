package com.nothing.airshare

import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Base64
import android.util.Log
import android.widget.Toast
import androidx.core.content.FileProvider
import com.nothing.airshare.proto.Proto
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/**
 * The phone half of two-way clipboard sync — the same rules as the Mac's ClipSync:
 *  - an echo of something we sent in the last 30 s is ignored, and so is a clip
 *    received in the last 10 s (it can arrive over Wi-Fi *and* ADB);
 *  - a copy made while the Mac was unreachable is sent when it comes back, but
 *    only if the Mac has nothing newer (compared by age, so clocks don't matter)
 *    and it is less than 5 minutes old;
 *  - sensitive clips (password managers) are never sent.
 */
object PhoneClipboard {
    private const val TAG = "PhoneClipboard"
    private const val PENDING_MAX_AGE_MS = 300_000L

    private val lock = Any()
    private val sent = RecentHashes(30_000)
    private val received = RecentHashes(10_000)
    private var current: String? = null
    private var changedAt = 0L  // SystemClock.elapsedRealtime()
    private var pending: Pending? = null
    private val main = Handler(Looper.getMainLooper())

    private class Pending(val text: String, val hash: String, val changedAt: Long)

    fun sha256(bytes: ByteArray): String = Proto.hex(MessageDigest.getInstance("SHA-256").digest(bytes))
    fun sha256(text: String) = sha256(text.toByteArray(Charsets.UTF_8))

    /** True when a clip is marked sensitive (password managers, Android 13+). */
    fun isSensitive(clip: ClipData?): Boolean =
        clip?.description?.extras?.getBoolean("android.content.extra.IS_SENSITIVE", false) == true

    /** First text item of a clip, if any. */
    fun textOf(clip: ClipData?): String? {
        if (clip == null || clip.itemCount == 0) return null
        return clip.getItemAt(0).text?.toString()
    }

    /** How long ago a clip was copied (from its timestamp), or null if unknown. */
    fun ageOf(clip: ClipData?): Long? =
        clip?.description?.timestamp?.takeIf { it > 0 }?.let { (System.currentTimeMillis() - it).coerceAtLeast(0) }

    /**
     * A local copy: the clipboard listener (Android only delivers it while the app
     * is in the foreground), a catch-up read when the app regains focus, the "Send
     * clipboard" action, or shared text. [ageMs] = how long ago it was copied, so
     * an old clip can't overwrite a newer one on the Mac. [force] = the user
     * explicitly asked to send it now. Returns true if it went out.
     */
    fun onLocalText(
        ctx: Context, text: String?, sensitive: Boolean = false, force: Boolean = false, ageMs: Long? = null,
    ): Boolean {
        if (!Prefs.clipSync(ctx)) return false
        val now = SystemClock.elapsedRealtime()
        if (sensitive) {
            synchronized(lock) { current = null; changedAt = now; pending = null }
            Log.d(TAG, "Sensitive clip not synced")
            return false
        }
        if (text.isNullOrEmpty()) return false
        if (text.toByteArray(Charsets.UTF_8).size > Proto.MAX_CLIP_TEXT_BYTES) {
            Log.d(TAG, "Clip too large to sync")
            return false
        }
        val hash = sha256(text)
        val age = if (force) null else ageMs
        val at = now - (age ?: 0L)
        synchronized(lock) {
            if (!force && hash == current) return false
            if (!force && received.contains(hash)) {
                current = hash  // our own write of a clip that came from the Mac
                return false
            }
            current = hash
            changedAt = at
        }
        if (age != null && age > PENDING_MAX_AGE_MS) return false  // too old to be worth syncing
        return deliver(text, hash, at, age)
    }

    /** Sent clips stay pending until the Mac confirms them (clip_ack), so one
     *  lost with a dying connection is resent when the session is back. */
    private fun deliver(text: String, hash: String, at: Long, ageMs: Long?): Boolean {
        sent.add(hash)
        synchronized(lock) { if (current == hash) pending = Pending(text, hash, at) }
        return MacSession.sendClip(text, hash, ageMs)
    }

    /** The Mac confirmed a clip we sent. */
    fun onAck(id: String) {
        synchronized(lock) { if (pending?.hash == id) pending = null }
    }

    /** The session to the Mac just came up: deliver a copy made while it was away. */
    fun onLinkUp() {
        val p = synchronized(lock) { pending } ?: return
        val age = SystemClock.elapsedRealtime() - p.changedAt
        if (age > PENDING_MAX_AGE_MS || p.hash != synchronized(lock) { current }) {
            synchronized(lock) { pending = null }
            return
        }
        Log.d(TAG, "Re-sending a clip the Mac hasn't confirmed")
        deliver(p.text, p.hash, p.changedAt, age)
    }

    /** A clip pushed by the Mac over the session; always acknowledged (even when
     *  ignored) so the Mac stops holding it for a resend. */
    fun onRemote(ctx: Context, msg: JSONObject) {
        val data = msg.optString("data", "")
        if (data.isEmpty()) return
        val ageMs = if (msg.has("age")) msg.optLong("age", -1).takeIf { it >= 0 } else null
        try {
            when (msg.optString("format", "text")) {
                "text" -> applyText(ctx, data, ageMs)
                "image/png" -> {
                    val png = try { Base64.decode(data, Base64.DEFAULT) } catch (e: IllegalArgumentException) { null }
                    if (png != null) applyImage(ctx, png, ageMs)
                }
            }
        } finally {
            msg.optString("id").takeIf { it.isNotEmpty() }?.let {
                MacSession.sendJson(JSONObject().put("type", "clip_ack").put("id", it.take(64)))
            }
        }
    }

    /** Text from the Mac (session or ADB broadcast). False if it was ignored. */
    fun applyText(ctx: Context, text: String, ageMs: Long? = null): Boolean {
        if (text.toByteArray(Charsets.UTF_8).size > Proto.MAX_CLIP_TEXT_BYTES) return false
        if (!accept(ctx, sha256(text), ageMs)) return false
        main.post {
            try {
                clipboard(ctx).setPrimaryClip(ClipData.newPlainText("Nothing AirShare", text))
            } catch (e: Exception) {
                Log.e(TAG, "Couldn't set the clipboard: ${e.message}")
            }
        }
        return true
    }

    /**
     * An image copied on the Mac: it goes on the phone's clipboard through our
     * FileProvider, so it can be pasted into any app (it used to only be saved
     * to Downloads, and only over ADB).
     */
    fun applyImage(ctx: Context, png: ByteArray, ageMs: Long? = null): Boolean {
        if (png.isEmpty() || png.size > Proto.MAX_CLIP_IMAGE_BYTES) return false
        if (!accept(ctx, sha256(png), ageMs)) return false
        val dir = File(ctx.cacheDir, "clips").apply { mkdirs() }
        dir.listFiles()?.sortedByDescending { it.lastModified() }?.drop(2)?.forEach { it.delete() }
        val file = File(dir, "clip-${System.currentTimeMillis()}.png")
        return try {
            file.writeBytes(png)
            val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", file)
            main.post {
                try {
                    clipboard(ctx).setPrimaryClip(ClipData.newUri(ctx.contentResolver, "Image from Mac", uri))
                    Toast.makeText(ctx, "Image copied from Mac", Toast.LENGTH_SHORT).show()
                } catch (e: Exception) {
                    Log.e(TAG, "Couldn't put the image on the clipboard: ${e.message}")
                }
            }
            true
        } catch (e: Exception) {
            Log.e(TAG, "Couldn't store the clipboard image: ${e.message}")
            false
        }
    }

    /** Echo / duplicate / staleness checks shared by every incoming clip. */
    private fun accept(ctx: Context, hash: String, ageMs: Long?): Boolean {
        if (!Prefs.clipSync(ctx)) return false
        val now = SystemClock.elapsedRealtime()
        synchronized(lock) {
            if (sent.contains(hash) || received.contains(hash) || hash == current) return false
            if (ageMs != null && (ageMs > PENDING_MAX_AGE_MS || now - ageMs <= changedAt)) {
                Log.d(TAG, "Ignored an older clip from the Mac (ours is newer)")
                return false
            }
            received.add(hash)
            current = hash
            changedAt = now - (ageMs ?: 0L)
            pending = null
        }
        return true
    }

    /** Our own image clips (FileProvider URIs) must not be read back as local copies. */
    fun isOwnClip(ctx: Context, clip: ClipData?): Boolean {
        val uri = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.uri ?: return false
        return uri.authority == "${ctx.packageName}.fileprovider"
    }

    fun hasTextMime(clip: ClipData?): Boolean =
        clip?.description?.let { it.hasMimeType(ClipDescription.MIMETYPE_TEXT_PLAIN) || it.hasMimeType(ClipDescription.MIMETYPE_TEXT_HTML) } == true

    private fun clipboard(ctx: Context) = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
}

/** Hashes seen within the last [ttlMs] milliseconds. */
class RecentHashes(private val ttlMs: Long) {
    private val items = LinkedHashMap<String, Long>()

    @Synchronized
    fun add(hash: String) {
        val now = SystemClock.elapsedRealtime()
        items.entries.removeAll { now - it.value >= ttlMs }
        items[hash] = now
    }

    @Synchronized
    fun contains(hash: String): Boolean {
        val t = items[hash] ?: return false
        return SystemClock.elapsedRealtime() - t < ttlMs
    }
}
