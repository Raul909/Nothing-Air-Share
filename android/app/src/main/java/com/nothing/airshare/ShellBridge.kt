package com.nothing.airshare

import android.content.ClipData
import android.content.ClipDescription
import android.os.Binder
import android.os.IBinder
import android.os.Parcel
import java.io.BufferedReader
import java.io.File
import java.io.InputStreamReader
import java.lang.reflect.Method
import java.lang.reflect.Proxy
import java.security.MessageDigest
import java.util.Base64
import kotlin.concurrent.thread
import kotlin.system.exitProcess

/**
 * Runs on the phone as the ADB shell user, started by the Mac with
 *
 *     CLASSPATH=<this APK> app_process /system/bin com.nothing.airshare.ShellBridge [quiet]
 *
 * Since Android 10 an app can only read the clipboard while it is in the
 * foreground, so the app alone can't notice copies made in other apps. The shell
 * user holds READ_CLIPBOARD_IN_BACKGROUND, which is how this bridge makes
 * phone → Mac clipboard sync work all the time over ADB. (The old approach,
 * `cmd clipboard get-text`, doesn't exist on stock Android.)
 *
 * stdout: READY · CAPS:PING · TICK · CLIP:<age ms>:<base64> · CLIPSYNC:<0|1> ·
 *         FOCUS:<zen> · FILE:<size>:<name> · ACK:<id> · SETERR:<id> · PONG · ERR:<msg>
 * stdin:  SET:<age ms or -1>:<id>:<base64>   (Mac → phone clipboard)
 *         PING                               (answered with PONG)
 *
 * Android tells it about clipboard changes; the rest is checked every few seconds,
 * less often while the screen is off. With "quiet" (a Mac app from v2.13 on) it
 * says nothing while nothing happens, so the phone's Wi-Fi can sleep; without it,
 * it sends a TICK every few seconds, which older Mac apps insist on.
 *
 * No app Context exists here — only framework classes and reflection.
 */
object ShellBridge {
    private const val BASE = "/sdcard/Android/data/com.nothing.airshare/files"
    private const val CHECK_MS = 5_000L
    private const val CHECK_ASLEEP_MS = 10_000L
    /** Without clipboard notifications (they need a hidden API) it has to be polled. */
    private const val POLL_MS = 400L
    private const val POLL_ASLEEP_MS = 2_000L
    private const val MAX_TEXT_BYTES = 1_000_000

    private val out = System.out
    @Volatile private var selfSetHash: String? = null
    private val clipSignal = Object()
    private var clipChanged = false  // guarded by clipSignal

    private fun emit(line: String) = synchronized(out) {
        out.print(line)
        out.print('\n')
        out.flush()
    }

    @JvmStatic
    fun main(args: Array<String>) {
        val clipboard = try {
            ShellClipboard()
        } catch (t: Throwable) {
            emit("ERR:clipboard service unavailable: $t")
            exitProcess(2)
        }
        val quiet = "quiet" in args
        emit("READY")
        emit("CAPS:PING")

        // Mac → phone. EOF means the Mac (or adb) went away: exit with it.
        thread(name = "stdin", isDaemon = true) {
            try {
                BufferedReader(InputStreamReader(System.`in`, Charsets.UTF_8)).forEachLine { line ->
                    when {
                        line.startsWith("SET:") -> handleSet(clipboard, line.substring(4))
                        line == "PING" -> emit("PONG")
                    }
                }
            } catch (_: Throwable) {
            }
            exitProcess(0)
        }

        val notified = clipboard.onChange {
            synchronized(clipSignal) { clipChanged = true; clipSignal.notifyAll() }
        }
        val screen = Screen()
        val zen = ZenMode()
        var lastStamp = Long.MIN_VALUE
        var lastSync: Boolean? = null
        var lastZen: String? = null
        var lastFiles = emptyMap<String, String>()
        var nextCheck = 0L
        while (true) {
            val screenOn = screen.isOn()
            try {
                val syncOn = clipSyncOn()
                if (syncOn != lastSync) {
                    emit("CLIPSYNC:${if (syncOn) 1 else 0}")
                    lastSync = syncOn
                }
                if (syncOn) lastStamp = pollClipboard(clipboard, lastStamp)
                if (now() >= nextCheck) {
                    if (!quiet) emit("TICK")
                    zen.current()?.let { if (it != lastZen) { emit("FOCUS:$it"); lastZen = it } }
                    lastFiles = listOutbox(lastFiles)
                    nextCheck = now() + if (screenOn || !quiet) CHECK_MS else CHECK_ASLEEP_MS
                }
            } catch (t: Throwable) {
                emit("ERR:${t.javaClass.simpleName}: ${t.message}")
                if (now() >= nextCheck) nextCheck = now() + CHECK_MS
            }
            val untilCheck = (nextCheck - now()).coerceAtLeast(1)
            waitForClip(when {
                notified -> untilCheck
                screenOn -> minOf(untilCheck, POLL_MS)
                else -> minOf(untilCheck, POLL_ASLEEP_MS)
            })
        }
    }

    private fun now() = System.nanoTime() / 1_000_000

    private fun waitForClip(ms: Long) = synchronized(clipSignal) {
        if (!clipChanged) clipSignal.wait(ms)
        clipChanged = false
    }

    private fun clipSyncOn() = !File(BASE, ".clip_sync_off").exists()

    /**
     * Mac → phone. With an age (a copy re-sent after a reconnect) a newer clip
     * already on the phone is kept. Either way the Mac gets ACK:<id> so it stops
     * holding the clip; SETERR:<id> makes it try the Wi-Fi session instead.
     */
    private fun handleSet(clipboard: ShellClipboard, payload: String) {
        val parts = payload.split(":", limit = 3)
        if (parts.size != 3) {
            emit("ERR:malformed SET")
            return
        }
        val age = parts[0].toLongOrNull() ?: -1L
        val id = parts[1].take(64)
        if (!clipSyncOn()) {  // switched off a moment ago: the Mac just hasn't heard yet
            emit("ACK:$id")
            return
        }
        try {
            val text = String(Base64.getDecoder().decode(parts[2]), Charsets.UTF_8)
            val stamp = if (age >= 0) clipboard.description()?.timestamp ?: 0L else 0L
            if (stamp > 0 && stamp > System.currentTimeMillis() - age) {
                emit("ACK:$id")  // the phone's own copy is newer: keep it
                return
            }
            selfSetHash = sha256(text)
            clipboard.set(text)
            emit("ACK:$id")
        } catch (t: Throwable) {
            emit("SETERR:$id")
            emit("ERR:set failed: $t")
        }
    }

    /**
     * Reading a clip from another app shows Android's "pasted from your clipboard"
     * toast, so the cheap description (which carries the copy time) is polled and
     * the clip itself is read only when it actually changed.
     */
    private fun pollClipboard(clipboard: ShellClipboard, lastStamp: Long): Long {
        val desc = clipboard.description()
        val stamp = desc?.timestamp ?: 0L
        if (desc == null || (stamp != 0L && stamp == lastStamp)) return if (desc == null) Long.MIN_VALUE else stamp
        // Images, URIs etc. aren't synced from the phone; don't read them (and
        // trigger the toast) just to find that out.
        if (!desc.hasMimeType("text/*")) return stamp
        val clip = clipboard.primaryClip() ?: return stamp
        val sensitive = desc.extras?.getBoolean("android.content.extra.IS_SENSITIVE", false) == true
        val text = if (clip.itemCount > 0) clip.getItemAt(0).text?.toString() else null
        if (sensitive || text.isNullOrEmpty()) return stamp
        val hash = sha256(text)
        if (stamp == 0L) {
            // No timestamp on this ROM: fall back to comparing content.
            if (hash == lastTextHash) return stamp
        }
        lastTextHash = hash
        if (hash == selfSetHash) return stamp  // what the Mac just gave us
        val bytes = text.toByteArray(Charsets.UTF_8)
        if (bytes.size > MAX_TEXT_BYTES) return stamp
        val age = if (stamp > 0) (System.currentTimeMillis() - stamp).coerceAtLeast(0) else 0
        emit("CLIP:$age:${Base64.getEncoder().encodeToString(bytes)}")
        return stamp
    }

    private var lastTextHash: String? = null

    /**
     * New files in the ToMac queue (hidden names are still being written). Files
     * are told apart by name, size and time, so a new file reusing the name of
     * one the Mac just pulled is still announced.
     */
    private fun listOutbox(previous: Map<String, String>): Map<String, String> {
        val files = File(BASE, "ToMac").listFiles()?.filter { it.isFile && !it.name.startsWith(".") } ?: return previous
        val current = files.associate { it.name to "${it.length()}:${it.lastModified()}" }
        for (f in files) {
            if (previous[f.name] != current[f.name] && '\n' !in f.name) emit("FILE:${f.length()}:${f.name}")
        }
        return current
    }

    private fun sha256(text: String): String =
        MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
}

/** A system service's hidden binder interface (null if this Android has none). */
private fun systemService(name: String, stub: String): Any? {
    val binder = Class.forName("android.os.ServiceManager")
        .getMethod("getService", String::class.java).invoke(null, name) as IBinder?
    return Class.forName("$stub\$Stub").getMethod("asInterface", IBinder::class.java).invoke(null, binder)
}

/** Whether the phone is in use (assumed so if Android won't say). */
private class Screen {
    private val power = try { systemService("power", "android.os.IPowerManager") } catch (_: Throwable) { null }
    private val isInteractive = power?.javaClass?.methods?.firstOrNull { it.name == "isInteractive" && it.parameterCount == 0 }

    fun isOn(): Boolean = try {
        isInteractive?.invoke(power) as? Boolean ?: true
    } catch (_: Throwable) {
        true
    }
}

/** Do Not Disturb, as the number in Settings.Global.ZEN_MODE (0 = off). */
private class ZenMode {
    private val notifications = try { systemService("notification", "android.app.INotificationManager") } catch (_: Throwable) { null }
    private val getZenMode = notifications?.javaClass?.methods?.firstOrNull { it.name == "getZenMode" && it.parameterCount == 0 }

    fun current(): String? = try {
        (getZenMode?.invoke(notifications) as? Int)?.toString() ?: fromSettings()
    } catch (_: Throwable) {
        fromSettings()
    }

    /** Starts a process, so only when the call above isn't available. */
    private fun fromSettings(): String? = try {
        val p = ProcessBuilder("settings", "get", "global", "zen_mode").redirectErrorStream(true).start()
        val value = p.inputStream.bufferedReader().readText().trim()
        p.waitFor()
        value.takeIf { it.isNotEmpty() && it.all(Char::isDigit) }
    } catch (_: Exception) {
        null
    }
}

/**
 * The system clipboard service through its hidden binder interface. Every
 * Android release changed the method signatures (package, attribution tag, user
 * id, device id…), so arguments are filled in by parameter type: the first
 * String is our package, later Strings are null, ints are user/device 0.
 */
private class ShellClipboard {
    private val service: Any
    private val getClip: Method
    private val getDescription: Method?
    private val setClip: Method

    init {
        service = systemService("clipboard", "android.content.IClipboard") ?: error("no clipboard service")
        val methods = service.javaClass.methods
        getClip = methods.first { it.name == "getPrimaryClip" }
        getDescription = methods.firstOrNull { it.name == "getPrimaryClipDescription" }
        setClip = methods.first { it.name == "setPrimaryClip" }
    }

    private var listener: Any? = null  // kept, so it isn't garbage-collected

    /**
     * Have [changed] called (on a binder thread) after every clipboard change.
     * False if this Android version doesn't allow it.
     */
    fun onChange(changed: () -> Unit): Boolean = try {
        val type = Class.forName(LISTENER)
        val receiver = object : Binder() {
            override fun onTransact(code: Int, data: Parcel, reply: Parcel?, flags: Int): Boolean {
                if (code != FIRST_CALL_TRANSACTION) return super.onTransact(code, data, reply, flags)
                changed()  // dispatchPrimaryClipChanged(), the interface's only method
                return true
            }
        }
        receiver.attachInterface(null, LISTENER)
        val proxy = Proxy.newProxyInstance(type.classLoader, arrayOf(type)) { self, method, args ->
            when (method.name) {
                "asBinder" -> receiver
                "hashCode" -> System.identityHashCode(self)
                "equals" -> self === args?.firstOrNull()
                "toString" -> "ShellClipboard listener"
                else -> { changed(); null }
            }
        }
        val add = service.javaClass.methods.first { it.name == "addPrimaryClipChangedListener" }
        add.invoke(service, *args(add, listener = proxy))
        listener = proxy
        true
    } catch (_: Throwable) {
        false
    }

    private fun args(method: Method, clip: ClipData? = null, listener: Any? = null): Array<Any?> {
        var strings = 0
        return method.parameterTypes.map { type ->
            when (type) {
                ClipData::class.java -> clip
                String::class.java -> if (strings++ == 0) "com.android.shell" else null
                Int::class.javaPrimitiveType -> 0
                Boolean::class.javaPrimitiveType -> false
                else -> if (listener != null && type.isInstance(listener)) listener else null
            }
        }.toTypedArray()
    }

    fun primaryClip(): ClipData? = getClip.invoke(service, *args(getClip)) as ClipData?

    fun description(): ClipDescription? =
        getDescription?.let { it.invoke(service, *args(it)) as ClipDescription? }
            ?: primaryClip()?.description

    fun set(text: String) {
        setClip.invoke(service, *args(setClip, ClipData.newPlainText("Nothing AirShare", text)))
    }

    private companion object {
        const val LISTENER = "android.content.IOnPrimaryClipChangedListener"
    }
}
