package com.nothing.airshare

import android.content.BroadcastReceiver
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaScannerConnection
import android.media.Ringtone
import android.media.RingtoneManager
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.widget.Toast
import com.nothing.airshare.proto.Proto
import java.io.File

/**
 * Commands from the Mac over `adb shell am broadcast`. The receiver requires
 * android.permission.DUMP, which the ADB shell holds and ordinary apps can't get,
 * so only the Mac (through ADB) can pair, set the clipboard or ring the phone.
 */
class ClipboardReceiver : BroadcastReceiver() {
    companion object {
        private const val TAG = "ClipboardReceiver"
        /** `am broadcast` reports result=0 even when nothing received it, so success is 165. */
        const val RESULT_OK = 165
        private const val RESULT_FAILED = 1

        private var activeRingtone: Ringtone? = null
        private var savedAlarmVolume = -1

        /** Play the alarm at full volume for 15 s (from ADB or the session). */
        fun ringPhone(context: Context) {
            if (!Prefs.findPhone(context)) {
                Log.d(TAG, "Find Phone requested but disabled in settings.")
                return
            }
            Power.init(context)
            Power.hold(20_000)  // until the alarm has stopped and its volume is restored
            try {
                activeRingtone?.let { if (it.isPlaying) it.stop() }
                val audio = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
                // "Rings at maximum volume" — the alarm stream may be turned down.
                try {
                    if (savedAlarmVolume < 0) savedAlarmVolume = audio.getStreamVolume(AudioManager.STREAM_ALARM)
                    audio.setStreamVolume(AudioManager.STREAM_ALARM, audio.getStreamMaxVolume(AudioManager.STREAM_ALARM), 0)
                } catch (e: SecurityException) {
                    Log.d(TAG, "Couldn't raise the alarm volume: ${e.message}")
                }
                val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
                    ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
                val ringtone = RingtoneManager.getRingtone(context, uri) ?: return
                ringtone.audioAttributes = AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ALARM)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build()
                ringtone.play()
                activeRingtone = ringtone
                Toast.makeText(context, "Finding Nothing Phone...", Toast.LENGTH_SHORT).show()
                Handler(Looper.getMainLooper()).postDelayed({
                    try {
                        if (ringtone.isPlaying) ringtone.stop()
                        if (activeRingtone === ringtone && savedAlarmVolume >= 0) {
                            audio.setStreamVolume(AudioManager.STREAM_ALARM, savedAlarmVolume, 0)
                            savedAlarmVolume = -1
                        }
                    } catch (e: Exception) {
                        Log.e(TAG, "Error stopping alarm: ${e.message}")
                    }
                }, 15_000)
            } catch (e: Exception) {
                Log.e(TAG, "Error triggering Find My Phone alarm: ${e.message}")
            }
        }
    }

    override fun onReceive(context: Context, intent: Intent) {
        Log.d(TAG, "Received ${intent.action}")
        when (intent.action) {
            "airshare.set_pin" -> setPin(context, intent.getStringExtra("pin"))
            "airshare.scan" -> scan(context, intent.getStringExtra("path"))
            "airshare.clip_image" -> clipFromFile(context, intent.getStringExtra("path"), image = true)
            "airshare.clip_file" -> clipFromFile(context, intent.getStringExtra("path"), image = false)
            "clipper.set" -> {
                val text = intent.getStringExtra("text")
                when {
                    !Prefs.clipSync(context) -> setResult(RESULT_FAILED, "Clipboard Sync is disabled in settings.", null)
                    text == null -> setResult(RESULT_FAILED, "No text provided.", null)
                    else -> {
                        PhoneClipboard.applyText(context, text)
                        setResult(RESULT_OK, "Text is copied into clipboard.", null)
                    }
                }
            }
            "clipper.get" -> {
                // Only works while the app is in the foreground on Android 10+.
                val clip = (context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).primaryClip
                val text = if (Prefs.clipSync(context)) PhoneClipboard.textOf(clip) else null
                if (text != null) setResult(-1, text, Bundle().apply { putString("data", text) }) else setResult(0, "", null)
            }
            "clipper.ring" -> ringPhone(context)
        }
    }

    /** Pairing over ADB: the Mac hands over its PIN, so nothing has to be typed. */
    private fun setPin(context: Context, pin: String?) {
        val value = pin?.trim().orEmpty()
        if (value.isEmpty() || value.length > Prefs.MAX_PIN_LENGTH || value.any { it < ' ' }) {
            setResult(RESULT_FAILED, "invalid", null)
            return
        }
        if (value == Prefs.pin(context)) {
            setResult(RESULT_OK, "unchanged", null)
            return
        }
        Prefs.of(context).edit().putString(Prefs.KEY_PIN, value).apply()
        MacSession.restart()
        Toast.makeText(context, "Paired with your Mac", Toast.LENGTH_SHORT).show()
        setResult(RESULT_OK, "updated", null)
    }

    /** Index a file the Mac pushed over ADB so it shows up in Files/Photos. */
    private fun scan(context: Context, path: String?) {
        @Suppress("DEPRECATION")
        val dropDir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NothingDrop")
        val file = path?.let { File(it) }
        if (file == null || !isInside(file, dropDir)) {
            setResult(RESULT_FAILED, "outside NothingDrop", null)
            return
        }
        // The receiver's own context may not bind services (Android 8/9 crash).
        MediaScannerConnection.scanFile(context.applicationContext, arrayOf(file.absolutePath), null, null)
        setResult(RESULT_OK, "ok", null)
    }

    /** Clipboard payloads too big for a broadcast (or images), pushed as files. */
    private fun clipFromFile(context: Context, path: String?, image: Boolean) {
        val inbox = Prefs.inboxDir(context)
        val file = path?.let { File(it) }
        if (inbox == null || file == null || !isInside(file, inbox) || !file.isFile) {
            setResult(RESULT_FAILED, "bad path", null)
            return
        }
        try {
            val limit = if (image) Proto.MAX_CLIP_IMAGE_BYTES else Proto.MAX_CLIP_TEXT_BYTES
            if (file.length() > limit) {
                setResult(RESULT_FAILED, "too large", null)
                return
            }
            val bytes = file.readBytes()
            if (image) PhoneClipboard.applyImage(context, bytes) else PhoneClipboard.applyText(context, String(bytes, Charsets.UTF_8))
            setResult(RESULT_OK, "ok", null)
        } catch (e: Exception) {
            Log.e(TAG, "Couldn't read clipboard payload: ${e.message}")
            setResult(RESULT_FAILED, "error", null)
        } finally {
            file.delete()
        }
    }

    private fun isInside(file: File, dir: File): Boolean = try {
        // /sdcard and /storage/emulated/0 are the same place: compare canonical paths.
        file.canonicalPath.startsWith(dir.canonicalPath + File.separator)
    } catch (e: Exception) {
        false
    }
}
