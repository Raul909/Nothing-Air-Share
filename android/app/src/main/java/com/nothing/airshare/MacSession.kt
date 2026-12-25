package com.nothing.airshare

import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import com.nothing.airshare.proto.AuthException
import com.nothing.airshare.proto.BusyException
import com.nothing.airshare.proto.PeerClosedException
import com.nothing.airshare.proto.Proto
import com.nothing.airshare.proto.ProtocolException
import com.nothing.airshare.proto.SecureChannel
import com.nothing.airshare.proto.VersionException
import org.json.JSONObject
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * The persistent, authenticated and encrypted connection to the Mac (protocol v2,
 * see PROTOCOL.md) — the transport for clipboard, DND, battery, trackpad, media
 * keys and Find Phone. It tries, in order: the last Mac that worked, the manual IP
 * from Settings or Macs found on the network, and finally the ADB tunnel
 * (127.0.0.1:53319) for networks that block device-to-device traffic.
 */
object MacSession {
    private const val TAG = "MacSession"
    /** Ping after this much silence. The Mac does the same a little earlier, so
     *  normally only one side has to — and rarely while the screen is off. */
    private const val HEARTBEAT_MS = 20_000L
    private const val IDLE_HEARTBEAT_MS = 200_000L
    private const val PONG_TIMEOUT_MS = 30_000L
    /** For when someone just picked the phone up, or the network changed. */
    private const val QUICK_PONG_MS = 8_000L
    private const val HELLO_TIMEOUT_MS = 15_000
    /** The heartbeat finds dead links; this is only a backstop. */
    private const val BACKSTOP_TIMEOUT_MS = 600_000
    private const val KNOCK_INTERVAL_MS = 10_000L
    private const val KNOCK_BLOCK_MS = 600_000L

    enum class Status { NOT_PAIRED, SEARCHING, CONNECTED, WRONG_PIN, LOCKED_OUT, MAC_OUTDATED }

    class Target(val host: String, val port: Int, val label: String, val tunnel: Boolean = false) {
        override fun equals(other: Any?) = other is Target && other.host == host && other.port == port
        override fun hashCode() = host.hashCode() * 31 + port
        override fun toString() = "$label ($host:$port)"
    }

    @Volatile private var appContext: Context? = null
    @Volatile private var appVersion = ""
    @Volatile var status = Status.SEARCHING
        private set
    @Volatile var macName: String? = null
        private set
    /** The Mac is also linked over ADB (so it pulls queued files itself). */
    @Volatile var macHasAdb = false
        private set
    /** The screen is off: ping and retry rarely, and let the phone sleep. */
    @Volatile var idle = false
        private set
    /** The Mac (v2.13+) understands that, and leaves a sleeping phone alone. */
    @Volatile private var macKnowsIdle = false
    @Volatile var currentTarget: Target? = null
        private set
    @Volatile private var lastGood: Target? = null
    @Volatile private var channel: SecureChannel? = null
    @Volatile private var heartbeat = newHeartbeat()
    private val heartbeatSignal = Object()
    /** Whoever last opened a connection to us while the Mac was away (see [onKnock]). */
    @Volatile private var knocker: Target? = null
    @Volatile private var lastKnock = -KNOCK_INTERVAL_MS
    @Volatile private var knocksBlockedUntil = 0L

    // All writes run on one thread, so any caller (including the UI thread from
    // the trackpad) can send without NetworkOnMainThreadException. When the
    // socket stalls, only stale pointer motion is dropped — never a click,
    // mouse-up or clip (a lost mouse-up used to leave the button held down).
    private val writer = ThreadPoolExecutor(1, 1, 0L, TimeUnit.MILLISECONDS, LinkedBlockingQueue())
    private const val MAX_QUEUED_MOTION = 64

    @Volatile private var running = false
    // Bumped on every start()/stop(); a loop only runs while its generation is current.
    @Volatile private var generation = 0
    private val retrySignal = Object()
    private var retryRequested = false  // guarded by retrySignal
    private val main = Handler(Looper.getMainLooper())

    /** UI listener, called on the main thread. */
    var statusListener: ((Status) -> Unit)? = null
    /** Service hooks, called on the session thread. */
    @Volatile var onConnected: (() -> Unit)? = null
    @Volatile var onStatusChanged: ((Status) -> Unit)? = null
    @Volatile var onMacInfo: (() -> Unit)? = null

    val isConnected: Boolean get() = status == Status.CONNECTED

    fun init(context: Context) {
        val ctx = context.applicationContext
        appContext = ctx
        appVersion = try {
            ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName ?: ""
        } catch (e: Exception) {
            ""
        }
    }

    @Synchronized
    fun start() {
        if (running) return
        running = true
        val gen = ++generation
        thread(name = "MacSession") { runLoop(gen) }
    }

    @Synchronized
    fun stop() {
        running = false
        generation++
        reconnectNow()
        closeChannel()
        setStatus(Status.SEARCHING)
    }

    /** Skip the remaining backoff (network came back, a Mac was discovered…). */
    fun reconnectNow() {
        synchronized(retrySignal) {
            retryRequested = true  // kept if the loop is busy with an attempt right now
            retrySignal.notifyAll()
        }
    }

    /** Is the Mac still there? Reconnects if it isn't, or if we weren't connected. */
    fun checkNow() {
        if (isConnected) probe(QUICK_PONG_MS) else reconnectNow()
    }

    /** The screen went off or came on. */
    fun setIdle(value: Boolean) {
        if (idle == value) return
        idle = value
        if (macKnowsIdle) sendIdle()
        if (!value) checkNow()
    }

    /**
     * Someone on the network connected to our file server. When we aren't connected
     * that may be the Mac asking us to come back — it "knocks" when it wakes up or
     * has something for us, because we retry only rarely while the screen is off.
     * Its address may be new, so it is tried too; it still has to prove it knows the
     * PIN, and a knock that leads to a wrong PIN blocks knocking for a while.
     */
    fun onKnock(ip: String) {
        val now = SystemClock.elapsedRealtime()
        if (now - lastKnock < KNOCK_INTERVAL_MS) return
        lastKnock = now
        if (!isConnected) {
            if (now < knocksBlockedUntil) return
            Power.hold(KNOCK_INTERVAL_MS)
            knocker = Target(ip, lastGood?.takeIf { !it.tunnel }?.port ?: Prefs.MAC_PORT, "Knock")
        }
        checkNow()
    }

    /** PIN or manual IP changed: drop the current session and connect again. */
    fun restart() {
        knocksBlockedUntil = 0L
        closeChannel()
        reconnectNow()
    }

    private fun isCurrent(gen: Int) = running && gen == generation

    /** Where the Mac might be, best guess first. */
    fun candidates(ctx: Context, knock: Target? = null): List<Target> {
        val list = LinkedHashSet<Target>()
        val manual = Prefs.manualMac(ctx)
        val discovered = SyncService.discoveredDevices.entries
            .filter { it.value.isMac }
            .mapNotNull { (name, d) -> d.host.hostAddress?.let { Target(it, d.port, name) } }
        val tunnel = Target("127.0.0.1", Prefs.ADB_TUNNEL_PORT, "ADB", tunnel = true)
        val all = if (manual != null) listOf(Target(manual.first, manual.second, "Manual IP")) + tunnel
                  else discovered + tunnel
        // With a manual IP only that Mac counts. Otherwise the last one that worked
        // is worth a try even if it isn't on the discovered list (discovery pauses
        // while the screen is off).
        lastGood?.let { if (manual == null || it in all) list += it }
        knock?.let { if (manual == null) list += it }
        list += all
        return list.toList()
    }

    /** For file transfers: the session's own endpoint first (the same Mac server). */
    fun fileTargets(ctx: Context): List<Target> {
        val list = LinkedHashSet<Target>()
        currentTarget?.let { list += it }
        list += candidates(ctx)
        return list.toList()
    }

    private fun runLoop(gen: Int) {
        val backoff = Backoff()
        var closedStreak = 0
        while (isCurrent(gen)) {
            val ctx = appContext ?: return
            val pin = Prefs.pin(ctx)
            if (pin.isEmpty()) {
                setStatus(Status.NOT_PAIRED)
                waitForRetry(10_000)
                continue
            }
            val secret = try {
                Proto.pinSecret(pin)
            } catch (e: Exception) {
                setStatus(Status.NOT_PAIRED)
                waitForRetry(10_000)
                continue
            }
            var sawAuth = false
            var sawBusy = false
            var sawClosed = false
            var established = false
            val knock = knocker.also { knocker = null }
            for (t in candidates(ctx, knock)) {
                if (!isCurrent(gen)) break
                try {
                    if (serve(gen, t, secret)) {
                        established = true
                        break
                    }
                } catch (e: AuthException) {
                    Log.w(TAG, "$t: PIN mismatch")
                    // Each attempt lets the other side test one PIN: don't let
                    // knocking make those come any faster.
                    if (knock != null) knocksBlockedUntil = SystemClock.elapsedRealtime() + KNOCK_BLOCK_MS
                    if (t !== knock) sawAuth = true
                } catch (e: BusyException) {
                    sawBusy = true
                } catch (e: VersionException) {
                    // Through the tunnel a hang-up just means the Mac app isn't running.
                    if (!t.tunnel) sawClosed = true
                    Log.d(TAG, "$t: ${e.message}")
                } catch (e: IOException) {
                    Log.d(TAG, "$t unreachable: ${e.message}")
                } catch (e: Exception) {
                    Log.e(TAG, "$t: unexpected error", e)
                }
            }
            if (!isCurrent(gen)) break
            if (established) {
                backoff.reset()
                closedStreak = 0
                if (idle) Power.hold(6_000)  // long enough for one try at getting back
                waitForRetry(1000)
                continue
            }
            closedStreak = if (sawClosed) closedStreak + 1 else 0
            setStatus(when {
                sawAuth -> Status.WRONG_PIN
                sawBusy -> Status.LOCKED_OUT
                closedStreak >= 3 -> Status.MAC_OUTDATED
                else -> Status.SEARCHING
            })
            val penalised = sawAuth || sawBusy
            // Being called back is a good reason to try eagerly again — unless the
            // Mac turned us away.
            if (waitForRetry(backoff.nextDelay(idle, penalised)) && !penalised) backoff.reset()
        }
    }

    /** Connect, authenticate and serve one session. True if one was established
     *  (the Mac answered our hello; it hangs up instead while it goes to sleep). */
    private fun serve(gen: Int, target: Target, secret: Proto.PinSecret): Boolean {
        val ctx = appContext ?: return false
        val socket = Socket()
        var established = false
        try {
            socket.tcpNoDelay = true
            socket.connect(InetSocketAddress(target.host, target.port), if (target.tunnel) 1500 else 4000)
            val ch = Proto.clientHandshake(socket, secret, Proto.PURPOSE_SESSION)
            socket.soTimeout = HELLO_TIMEOUT_MS
            // The Mac expects hello first: write it before the channel is published,
            // so a trackpad event sent from the UI can't sneak in ahead of it.
            ch.sendJson(JSONObject()
                .put("type", "hello")
                .put("name", Build.MODEL)
                .put("id", Prefs.deviceId(ctx))
                .put("app", appVersion)
                .put("filePort", Prefs.localPort(ctx))
                .put("clipSync", Prefs.clipSync(ctx)))
            synchronized(this) {
                if (!isCurrent(gen)) return false
                heartbeat = newHeartbeat()
                channel = ch
                currentTarget = target
            }
            macHasAdb = false
            macKnowsIdle = false
            try {
                while (isCurrent(gen) && channel === ch) {
                    val frame = ch.recv()
                    if (idle) Power.hold(1_000)  // the packet woke us only for an instant
                    heartbeat.heard()
                    if (frame.type != Proto.FRAME_JSON) continue
                    val msg = try {
                        frame.json()
                    } catch (e: ProtocolException) {
                        Log.w(TAG, "Skipping a malformed message: ${e.message}")
                        continue
                    }
                    try {
                        handleInbound(ctx, msg)
                    } catch (e: Exception) {
                        Log.e(TAG, "Error handling ${msg.optString("type")}", e)
                    }
                    if (!established && msg.optString("type") == "hello") {
                        established = true
                        socket.soTimeout = BACKSTOP_TIMEOUT_MS
                        lastGood = target
                        Log.d(TAG, "Connected to the Mac via $target")
                        setStatus(Status.CONNECTED)
                        startHeartbeat(ch)
                        onConnected?.invoke()
                        onMacInfo?.invoke()
                    }
                }
            } catch (e: IOException) {
                Log.d(TAG, "Session ended: ${e.message}")
            }
            return established
        } finally {
            synchronized(this) {
                if (channel?.socket === socket) {
                    channel = null
                    currentTarget = null
                }
            }
            synchronized(heartbeatSignal) { heartbeatSignal.notifyAll() }  // its thread ends now
            Power.stayAwake(false)
            try { socket.close() } catch (_: Exception) {}
            if (established && gen == generation && running) setStatus(Status.SEARCHING)
        }
    }

    private fun newHeartbeat() = Heartbeat(SystemClock::elapsedRealtime, SystemClock::uptimeMillis)

    /** One heartbeat thread per connection; it ends as soon as that channel does. */
    private fun startHeartbeat(ch: SecureChannel) = thread(name = "MacSession-hb", isDaemon = true) {
        while (true) {
            val due = synchronized(heartbeatSignal) {
                if (channel !== ch) return@thread
                val limit = if (idle && macKnowsIdle) IDLE_HEARTBEAT_MS else HEARTBEAT_MS
                heartbeat.due(limit).also { if (it > 0) heartbeatSignal.wait(it) }
            }
            when (due) {
                Heartbeat.PING -> probe(PONG_TIMEOUT_MS)
                Heartbeat.DEAD -> {
                    Log.d(TAG, "No answer from the Mac — dropping the session")
                    ch.close()
                    return@thread
                }
            }
        }
    }

    /** Ping the Mac; the heartbeat drops the session if no answer comes in time. */
    private fun probe(timeoutMs: Long) {
        val ping = synchronized(heartbeatSignal) {
            heartbeat.expectAnswer(timeoutMs).also { heartbeatSignal.notifyAll() }
        }
        if (ping) sendJson(JSONObject().put("type", "ping"))
    }

    private fun sendIdle() = sendJson(JSONObject().put("type", "idle").put("on", idle))

    /** True if someone asked for a retry meanwhile, false after [ms] of nothing. */
    private fun waitForRetry(ms: Long): Boolean = synchronized(retrySignal) {
        try {
            if (!retryRequested) retrySignal.wait(ms)
        } catch (_: InterruptedException) {
        }
        retryRequested.also { retryRequested = false }
    }

    private fun handleInbound(ctx: Context, msg: JSONObject) {
        when (msg.optString("type")) {
            "hello" -> {
                macName = msg.optString("name", "Mac").take(64).ifEmpty { "Mac" }
                macHasAdb = msg.optBoolean("adb", false)
                macKnowsIdle = msg.optBoolean("idle", false)
                if (macKnowsIdle && idle) sendIdle()
                Power.stayAwake(macHasAdb && !macKnowsIdle)
            }
            "status" -> {
                macHasAdb = msg.optBoolean("adb", macHasAdb)
                Power.stayAwake(macHasAdb && !macKnowsIdle)
                onMacInfo?.invoke()
            }
            "clip" -> PhoneClipboard.onRemote(ctx, msg)
            "clip_ack" -> PhoneClipboard.onAck(msg.optString("id"))
            "dnd" -> DndSync.applyFromMac(ctx, msg.optBoolean("on", false))
            "find_phone" -> main.post { ClipboardReceiver.ringPhone(ctx) }
            "ping" -> sendJson(JSONObject().put("type", "pong"))
            "pong" -> {}
        }
    }

    // ── Outbound API ─────────────────────────────────────────────────────────

    /** Queue a JSON message; false when there is no session to take it. */
    fun sendJson(msg: JSONObject): Boolean = send(Proto.FRAME_JSON, msg.toString().toByteArray(Charsets.UTF_8))

    private fun send(type: Int, body: ByteArray): Boolean {
        if (channel == null) return false
        if ((type == Proto.FRAME_MOVE || type == Proto.FRAME_SCROLL) && writer.queue.size > MAX_QUEUED_MOTION) return true
        writer.execute {
            val ch = channel ?: return@execute
            try {
                ch.send(type, body)
            } catch (e: Exception) {
                Log.d(TAG, "Send failed: ${e.message}")
                ch.close()
            }
        }
        return true
    }

    fun sendClip(text: String, id: String, ageMs: Long?): Boolean {
        val msg = JSONObject().put("type", "clip").put("format", "text").put("data", text).put("id", id)
        if (ageMs != null) msg.put("age", ageMs)
        return sendJson(msg)
    }

    fun sendBattery(level: Int, charging: Boolean) =
        sendJson(JSONObject().put("type", "battery").put("level", level).put("charging", charging))

    fun sendDnd(on: Boolean) = sendJson(JSONObject().put("type", "dnd").put("on", on))

    fun sendPrefs(ctx: Context) = sendJson(JSONObject().put("type", "prefs").put("clipSync", Prefs.clipSync(ctx)))

    fun sendMediaKey(key: String) = sendJson(JSONObject().put("type", "media_key").put("key", key))

    fun sendMouseClick() = sendJson(JSONObject().put("type", "mouse_click"))

    fun sendMouseRightClick() = sendJson(JSONObject().put("type", "mouse_right_click"))

    fun sendMouseDown() = sendJson(JSONObject().put("type", "mouse_down"))

    fun sendMouseUp() = sendJson(JSONObject().put("type", "mouse_up"))

    /** Trackpad move (scroll = false) or two-finger scroll. */
    fun sendDelta(scroll: Boolean, dx: Float, dy: Float) {
        val body = ByteBuffer.allocate(8).putFloat(dx).putFloat(dy).array()
        send(if (scroll) Proto.FRAME_SCROLL else Proto.FRAME_MOVE, body)
    }

    // ── Internals ────────────────────────────────────────────────────────────

    private fun setStatus(value: Status) {
        if (status == value) return
        status = value
        main.post { statusListener?.invoke(value) }
        onStatusChanged?.invoke(value)
    }

    private fun closeChannel() {
        channel?.close()
    }
}
