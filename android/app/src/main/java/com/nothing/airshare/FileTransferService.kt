package com.nothing.airshare

import android.content.Context
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.provider.OpenableColumns
import android.util.Log
import com.nothing.airshare.proto.AuthException
import com.nothing.airshare.proto.Proto
import com.nothing.airshare.proto.SecureChannel
import com.nothing.airshare.proto.VersionException
import org.json.JSONObject
import java.io.BufferedOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

/**
 * Authenticated, verified file transfers (protocol v2, purpose "file").
 *
 * Receiving: the Mac's file is written to a hidden .part file, checked against
 * its SHA-256, fsync'd and only then renamed into Downloads/NothingDrop; the Mac
 * is told "saved" only after that. Approval comes from a dialog when the app is
 * on screen, otherwise from a notification (transfers used to be declined
 * whenever the app wasn't open).
 *
 * Sending to the Mac: Wi-Fi, then the ADB tunnel; if neither works the file is
 * queued in ToMac, which the Mac pulls over ADB or the phone sends over Wi-Fi
 * once the session is back.
 */
object FileTransferService {
    private const val TAG = "TransferService"
    private const val APPROVAL_TIMEOUT_MS = 120_000L
    private const val BUFFER_SIZE = 256 * 1024
    private const val MIN_FREE_BYTES = 100L * 1024 * 1024
    /** Concurrent incoming connections (a flood can't spawn unlimited threads). */
    private const val MAX_CONNECTIONS = 8
    private val activeConnections = AtomicInteger(0)

    @Volatile var port: Int = Prefs.MAC_PORT
    @Volatile var appContext: Context? = null
    @Volatile private var serverSocket: ServerSocket? = null
    @Volatile private var isRunning = false
    // Bumped on every start/stop so a server thread from a previous start() can
    // never keep accepting after a restart (e.g. a local-port change).
    @Volatile private var generation = 0
    private val throttle = AuthThrottle()
    private val saveLock = Any()
    /** Outgoing transfers run one at a time, in order. */
    private val sendExecutor = Executors.newSingleThreadExecutor()

    // UI hooks (MainActivity) — all optional.
    @Volatile var progressHandler: ((progress: Double) -> Unit)? = null
    @Volatile var statusHandler: ((String) -> Unit)? = null
    /** Shows an Accept/Decline dialog (answered via [resolveApproval]); false if the app isn't on screen. */
    @Volatile var approvalUi: ((id: Int, sender: String, fileName: String, fileSize: Long) -> Boolean)? = null

    // Service hooks (SyncService): approval and result notifications.
    @Volatile var approvalNotifier: ((id: Int, sender: String, fileName: String, fileSize: Long) -> Unit)? = null
    @Volatile var approvalCancel: ((id: Int) -> Unit)? = null
    @Volatile var resultNotifier: ((title: String, text: String) -> Unit)? = null
    /** Called with the address of every device that connects to us. */
    @Volatile var onIncoming: ((ip: String) -> Unit)? = null

    private class PendingApproval(val sender: String, val fileName: String, val size: Long, val answer: (Boolean) -> Unit)
    private val pendingApprovals = ConcurrentHashMap<Int, PendingApproval>()
    private val nextApprovalId = AtomicInteger(1000)

    @Synchronized
    fun startServer() {
        if (isRunning) return
        isRunning = true
        val gen = ++generation
        thread(name = "FileTransferServer") { serve(gen) }
    }

    @Synchronized
    fun stopServer() {
        isRunning = false
        generation++
        try {
            serverSocket?.close()
        } catch (e: Exception) {
            Log.e(TAG, "Error closing server: ${e.message}")
        }
        serverSocket = null
    }

    private fun serve(gen: Int) {
        var server: ServerSocket? = null
        var bindAttempt = 0
        while (server == null && gen == generation) {
            try {
                server = ServerSocket().apply {
                    reuseAddress = true  // only takes effect before bind()
                    bind(InetSocketAddress(port))
                }
            } catch (e: Exception) {
                bindAttempt++
                Log.e(TAG, "Server bind failed (attempt $bindAttempt/5): ${e.message}")
                if (bindAttempt >= 5) {
                    synchronized(this) { if (gen == generation) isRunning = false }
                    return
                }
                try { Thread.sleep(1000L shl (bindAttempt - 1)) } catch (_: InterruptedException) {}
            }
        }
        if (server == null) return
        synchronized(this) {
            if (gen != generation) {
                server.close()
                return
            }
            serverSocket = server
        }
        Log.d(TAG, "TCP Server listening on port $port")
        try {
            while (gen == generation) {
                val client = server.accept()
                if (activeConnections.incrementAndGet() > MAX_CONNECTIONS) {
                    activeConnections.decrementAndGet()
                    try { client.close() } catch (_: Exception) {}
                    continue
                }
                thread(name = "FileTransfer-in") {
                    try {
                        handleIncomingConnection(client)
                    } finally {
                        activeConnections.decrementAndGet()
                    }
                }
            }
        } catch (e: Exception) {
            if (gen == generation) Log.e(TAG, "Server stopped unexpectedly: ${e.message}")
        } finally {
            try { server.close() } catch (_: Exception) {}
        }
    }

    /** Reduce a peer-supplied name to a plain file name ('../../x' can't escape). */
    fun safeFileName(name: String?): String {
        val base = (name ?: "").substringAfterLast('/').substringAfterLast('\\')
            .filter { it >= ' ' && it != '\u007f' }
            .trim().trimStart('.')
        return if (base.isEmpty()) "file.bin" else base.take(200)
    }

    private fun cleanLabel(value: String?, limit: Int = 64) =
        (value ?: "").filter { it >= ' ' && it != '\u007f' }.trim().take(limit)

    // ── Receiving (Mac → phone) ──────────────────────────────────────────────

    private fun handleIncomingConnection(socket: Socket) {
        val ctx = appContext
        val ip = socket.inetAddress?.hostAddress ?: "?"
        Power.hold(Proto.HANDSHAKE_TIMEOUT_MS.toLong())
        if (socket.inetAddress?.isLoopbackAddress == false) onIncoming?.invoke(ip)
        try {
            socket.use {
                if (ctx == null) return
                val pin = Prefs.pin(ctx)
                val secret = if (pin.isEmpty()) null else Proto.pinSecret(pin)
                val channel = try {
                    Proto.serverHandshake(socket, secret, setOf(Proto.PURPOSE_FILE), busy = throttle.isLocked(ip)).first
                } catch (e: AuthException) {
                    throttle.failure(ip)
                    updateStatus(if (secret == null) "Transfer refused — enter your Mac's PIN in Settings"
                                 else "Transfer refused: the sender's PIN doesn't match")
                    return
                }
                throttle.success(ip)
                Power.duringTransfer { receiveOffer(ctx, channel) }
            }
        } catch (e: VersionException) {
            Log.d(TAG, "Refused a pre-v2.11 sender at $ip")
            updateStatus("Your Mac's AirShare is out of date — update it to v2.11")
        } catch (e: Exception) {
            Log.d(TAG, "Incoming connection from $ip ended: ${e.message}")
        }
    }

    private fun receiveOffer(ctx: Context, channel: SecureChannel) {
        channel.socket.soTimeout = 30_000
        val offer = channel.recvJson()
        val size = offer.optLong("size", -1)
        if (offer.optString("type") != "offer" || size < 0) {
            channel.sendJson(JSONObject().put("type", "decline").put("reason", "invalid"))
            return
        }
        val fileName = safeFileName(offer.optString("name"))
        val sender = cleanLabel(offer.optString("sender")).ifEmpty { "Mac" }
        @Suppress("DEPRECATION")
        val dir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NothingDrop")
        dir.mkdirs()
        if (size > dir.usableSpace - MIN_FREE_BYTES) {
            channel.sendJson(JSONObject().put("type", "decline").put("reason", "storage"))
            updateStatus("Not enough space for $fileName")
            return
        }
        updateStatus("$sender wants to send $fileName")
        if (!requestApproval(sender, fileName, size)) {
            channel.sendJson(JSONObject().put("type", "decline").put("reason", "user"))
            updateStatus("Declined $fileName")
            return
        }
        channel.sendJson(JSONObject().put("type", "accept"))
        updateStatus("Receiving $fileName…")
        val part = File(dir, ".airshare-${SystemClock.elapsedRealtimeNanos()}.part")
        try {
            val progress = ProgressReporter(size)
            FileOutputStream(part).use { fos ->
                val out = BufferedOutputStream(fos, BUFFER_SIZE)
                Proto.receiveFileData(channel, size, out) { done, _ -> progress.report(done) }
                out.flush()
                fos.fd.sync()  // on disk before it becomes visible
            }
            val target = synchronized(saveLock) {
                uniqueFile(dir, fileName).also { if (!part.renameTo(it)) throw IOException("couldn't save ${it.name}") }
            }
            MediaScannerConnection.scanFile(ctx, arrayOf(target.absolutePath), null, null)
            channel.sendJson(JSONObject().put("type", "saved").put("name", target.name))
            Log.d(TAG, "Saved ${target.absolutePath}")
            updateStatus("Saved ${target.name} to Downloads/NothingDrop")
            resultNotifier?.invoke("Received ${target.name}", "Saved to Downloads/NothingDrop")
        } catch (e: Exception) {
            part.delete()  // never leave a truncated or corrupted file behind
            Log.e(TAG, "Receiving $fileName failed: ${e.message}")
            updateStatus("Receiving $fileName failed")
            try {
                channel.sendJson(JSONObject().put("type", "error").put("reason", (e.message ?: "error").take(200)))
            } catch (_: Exception) {
            }
        } finally {
            progressHandler?.invoke(1.0)
        }
    }

    private fun requestApproval(sender: String, fileName: String, size: Long): Boolean {
        val id = nextApprovalId.incrementAndGet()
        val answered = CountDownLatch(1)
        val accepted = AtomicBoolean(false)
        pendingApprovals[id] = PendingApproval(sender, fileName, size) { ok -> accepted.set(ok); answered.countDown() }
        val shown = try { approvalUi?.invoke(id, sender, fileName, size) == true } catch (e: Exception) { false }
        if (!shown) {
            val notifier = approvalNotifier
            if (notifier == null) {
                pendingApprovals.remove(id)
                Log.d(TAG, "Nobody can approve the transfer; declining")
                return false
            }
            notifier(id, sender, fileName, size)
        }
        val gotAnswer = answered.await(APPROVAL_TIMEOUT_MS, TimeUnit.MILLISECONDS)
        pendingApprovals.remove(id)
        approvalCancel?.invoke(id)
        return gotAnswer && accepted.get()
    }

    /** Accept/Decline from the dialog or the notification actions. */
    fun resolveApproval(id: Int, accept: Boolean) {
        pendingApprovals.remove(id)?.answer?.invoke(accept)
    }

    /** The dialog closed unanswered (the screen went away): ask in a notification instead. */
    fun moveApprovalToNotification(id: Int) {
        val p = pendingApprovals[id] ?: return
        approvalNotifier?.invoke(id, p.sender, p.fileName, p.size)
    }

    private fun uniqueFile(dir: File, fileName: String): File {
        var target = File(dir, fileName)
        val base = target.nameWithoutExtension
        val ext = target.extension
        var counter = 1
        while (target.exists()) {
            target = File(dir, if (ext.isNotEmpty()) "$base-$counter.$ext" else "$base-$counter")
            counter++
        }
        return target
    }

    // ── Sending (phone → Mac or another device) ──────────────────────────────

    enum class SendResult { SENT, DECLINED, FAILED, QUEUED }

    /** A shared file, opened but not read yet (see [openThen]). */
    private class Opened(val name: String, val pfd: ParcelFileDescriptor)

    /** A file to send, re-readable for every attempt. */
    private class Source(val name: String, val size: Long, private val opener: () -> InputStream, private val cleanup: () -> Unit) {
        fun stream(): InputStream = opener()
        fun dispose() = try { cleanup() } catch (_: Exception) {}

        companion object {
            fun open(ctx: Context, uri: Uri): Opened {
                rejectPrivateFile(ctx, uri)
                var name = "file.bin"
                try {
                    ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
                        if (it.moveToFirst() && !it.isNull(0)) name = it.getString(0) ?: name
                    }
                } catch (e: Exception) {
                    Log.d(TAG, "No metadata for $uri: ${e.message}")
                }
                // file:// URIs (and some providers) have no display name to query.
                if (name == "file.bin") uri.lastPathSegment?.takeIf { it.isNotBlank() }?.let { name = it }
                val pfd = ctx.contentResolver.openFileDescriptor(uri, "r") ?: throw IOException("can't open $name")
                return Opened(safeFileName(name), pfd)
            }

            /** Regular files are re-read through the open descriptor; pipes are spooled. */
            fun from(ctx: Context, opened: Opened): Source {
                val pfd = opened.pfd
                val seekable = pfd.statSize >= 0 && try {
                    ParcelFileDescriptor.AutoCloseInputStream(pfd.dup()).use { it.channel.position(0) }
                    true
                } catch (e: IOException) {
                    false
                }
                if (seekable) {
                    return Source(opened.name, pfd.statSize, {
                        ParcelFileDescriptor.AutoCloseInputStream(pfd.dup()).also { it.channel.position(0) }
                    }, { pfd.close() })
                }
                // The receiver needs the exact length up front.
                val tmp = File.createTempFile("send", ".bin", ctx.cacheDir)
                try {
                    ParcelFileDescriptor.AutoCloseInputStream(pfd).use { input ->
                        FileOutputStream(tmp).use { input.copyTo(it, BUFFER_SIZE) }
                    }
                } catch (e: Exception) {
                    tmp.delete()
                    throw e
                }
                return Source(opened.name, tmp.length(), { tmp.inputStream() }, { tmp.delete() })
            }

            fun of(file: File, name: String) = Source(name, file.length(), { file.inputStream() }, {})

            /** Another app could share a file:// URI into our private storage (the PIN lives there). */
            private fun rejectPrivateFile(ctx: Context, uri: Uri) {
                if (uri.scheme != "file") return
                val path = File(uri.path ?: throw IOException("bad file URI")).canonicalPath
                val private = listOfNotNull(ctx.dataDir, ctx.filesDir.parentFile).map { it.canonicalPath }
                if (private.any { path == it || path.startsWith(it + File.separator) }) {
                    throw SecurityException("refusing to send the app's private files")
                }
            }
        }
    }

    /**
     * Shared files are opened as soon as they arrive: the share's read permission
     * ends with the screen that received it, but an open descriptor stays readable
     * — so files further down a multi-file share aren't lost while earlier ones
     * wait for the Mac. Then they're handed to [action] one at a time.
     */
    private fun openThen(ctx: Context, uris: List<Uri>, action: (Context, Source) -> Unit) {
        val app = ctx.applicationContext
        thread(name = "share-open") {
            val opened = uris.mapNotNull { uri ->
                try {
                    Source.open(app, uri)
                } catch (e: Exception) {
                    Log.e(TAG, "Can't read $uri", e)
                    updateStatus("Can't read a shared file: ${e.message}")
                    null
                }
            }
            for (item in opened) {
                val source = try {
                    Source.from(app, item)
                } catch (e: Exception) {
                    updateStatus("Can't read ${item.name}: ${e.message}")
                    continue
                }
                sendExecutor.execute {
                    try {
                        Power.duringTransfer { action(app, source) }
                    } catch (e: Exception) {
                        Log.e(TAG, "Transfer of ${source.name} failed", e)
                        updateStatus("Couldn't send ${source.name}: ${e.message}")
                    } finally {
                        source.dispose()
                        progressHandler?.invoke(1.0)
                    }
                }
            }
        }
    }

    private fun attempt(ctx: Context, host: String, port: Int, source: Source, timeoutMs: Int = 5000): Proto.TransferResult {
        val pin = Prefs.pin(ctx)
        if (pin.isEmpty()) throw AuthException("not paired")
        Socket().use { socket ->
            socket.tcpNoDelay = true
            socket.connect(InetSocketAddress(host, port), timeoutMs)
            val channel = Proto.clientHandshake(socket, Proto.pinSecret(pin), Proto.PURPOSE_FILE)
            updateStatus("Waiting for approval…")
            val progress = ProgressReporter(source.size)
            var started = false
            return source.stream().use { input ->
                Proto.sendFile(channel, input, source.name, source.size, Build.MODEL) { sent, _ ->
                    if (!started) {
                        started = true
                        updateStatus("Sending ${source.name}…")
                    }
                    progress.report(sent)
                }
            }
        }
    }

    /** Try every way to reach the Mac; null if none answered. */
    private fun tryMac(ctx: Context, source: Source): Proto.TransferResult? {
        for (target in MacSession.fileTargets(ctx)) {
            try {
                return attempt(ctx, target.host, target.port, source, if (target.tunnel) 1500 else 5000)
            } catch (e: AuthException) {
                Log.w(TAG, "$target: PIN mismatch")
            } catch (e: IOException) {
                Log.d(TAG, "$target: ${e.message}")
            }
        }
        return null
    }

    /** Only a Decline click on the Mac drops a file; a prompt nobody answered doesn't. */
    private fun isFinal(result: Proto.TransferResult) =
        result.ok || (result.outcome == Proto.Outcome.DECLINED && result.detail == "user")

    /** Send Files / Share sheet → Mac, with fallbacks. */
    fun sendToMac(ctx: Context, uris: List<Uri>) = openThen(ctx, uris) { app, source -> sendOneToMac(app, source) }

    /**
     * Same rule as the Mac uses the other way: a silent ADB transfer when the Mac
     * has ADB (queued here, pulled within seconds), otherwise an authenticated
     * Wi-Fi transfer the Mac accepts, otherwise queued until the Mac is back.
     */
    private fun sendOneToMac(ctx: Context, source: Source): SendResult {
        if (MacSession.isConnected && !MacSession.macHasAdb) {
            updateStatus("Connecting to your Mac…")
            val result = tryMac(ctx, source)
            if (result != null) {
                val outcome = report(source.name, "your Mac", result)
                if (isFinal(result)) return outcome
            }
        }
        queueForMac(ctx, source)
        updateStatus(if (MacSession.isConnected && MacSession.macHasAdb) "Sending ${source.name} over ADB…"
                     else "Queued ${source.name} — it will reach your Mac when it reconnects")
        return SendResult.QUEUED
    }

    /** The drawer's SEND next to a specific nearby device: direct, no queue. */
    fun sendToDevice(ctx: Context, uris: List<Uri>, host: String, port: Int, label: String) =
        openThen(ctx, uris) { app, source ->
            try {
                updateStatus("Connecting to $label…")
                report(source.name, label, attempt(app, host, port, source))
            } catch (e: AuthException) {
                updateStatus("$label uses a different PIN")
            } catch (e: VersionException) {
                updateStatus("$label runs an older AirShare — update it to v2.11")
            }
        }

    private fun report(name: String, to: String, result: Proto.TransferResult): SendResult {
        Log.d(TAG, "Sending $name to $to: ${result.outcome} ${result.detail}")
        return when (result.outcome) {
            Proto.Outcome.SAVED -> { updateStatus("Sent $name to $to"); SendResult.SENT }
            Proto.Outcome.DECLINED -> {
                updateStatus(if (result.detail == "user") "$to declined $name" else "$to didn't answer about $name")
                SendResult.DECLINED
            }
            Proto.Outcome.FAILED -> { updateStatus("$to couldn't save $name: ${result.detail}"); SendResult.FAILED }
        }
    }

    /**
     * Copy into ToMac under a hidden .part name and rename when complete: the Mac
     * lists this folder over ADB and would otherwise pull a half-written file.
     */
    private fun queueForMac(ctx: Context, source: Source) {
        val dir = Prefs.outboxDir(ctx) ?: throw IOException("storage unavailable")
        dir.mkdirs()
        val part = File(dir, ".${SystemClock.elapsedRealtimeNanos()}.part")
        try {
            source.stream().use { input -> FileOutputStream(part).use { input.copyTo(it, BUFFER_SIZE) } }
            synchronized(saveLock) {
                val target = uniqueFile(dir, source.name)
                if (!part.renameTo(target)) throw IOException("couldn't queue ${source.name}")
            }
        } finally {
            part.delete()
        }
    }

    /** Queue shared files for the Mac without trying Wi-Fi first. */
    fun queueForMac(ctx: Context, uris: List<Uri>) = openThen(ctx, uris) { app, source ->
        queueForMac(app, source)
        updateStatus("Added to sync queue: ${source.name}")
    }

    /**
     * Over Wi-Fi only (the Mac reported no ADB link): send what's waiting in the
     * queue. Each file is claimed by hiding it first, so an ADB pull that starts
     * meanwhile can't deliver it a second time. A file leaves the queue only once
     * saved or explicitly declined; if nobody answers on the Mac it stays queued.
     */
    fun drainOutbox(ctx: Context) {
        val app = ctx.applicationContext
        sendExecutor.execute {
            val dir = Prefs.outboxDir(app) ?: return@execute
            val files = dir.listFiles()?.filter { it.isFile && !it.name.startsWith(".") }?.sortedBy { it.lastModified() }
                ?: return@execute
            for (file in files) {
                if (!MacSession.isConnected || MacSession.macHasAdb) break
                val claimed = File(dir, ".lan-${file.name}")
                if (!file.renameTo(claimed)) continue
                var keep = true
                try {
                    val result = Power.duringTransfer { tryMac(app, Source.of(claimed, file.name)) } ?: break
                    report(file.name, "your Mac", result)
                    keep = !isFinal(result)
                    if (keep) break  // the Mac is busy or unattended: try again on the next connection
                } finally {
                    if (keep) claimed.renameTo(file) else claimed.delete()
                    progressHandler?.invoke(1.0)
                }
            }
        }
    }

    /** After a crash: put claimed files back in the queue and remove our temp files. */
    fun recoverOutbox(ctx: Context) {
        val dir = Prefs.outboxDir(ctx) ?: return
        dir.mkdirs()
        dir.listFiles()?.forEach { f ->
            when {
                f.name.startsWith(".lan-") -> f.renameTo(File(dir, f.name.removePrefix(".lan-")))
                // Only our own hidden temp files — a queued "download.part" is real.
                f.name.startsWith(".") && f.name.endsWith(".part") -> f.delete()
            }
        }
        @Suppress("DEPRECATION")
        val drop = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NothingDrop")
        val stale = System.currentTimeMillis() - 3_600_000L
        drop.listFiles()?.filter { it.name.startsWith(".airshare-") && it.name.endsWith(".part") && it.lastModified() < stale }
            ?.forEach { it.delete() }
    }

    private fun updateStatus(msg: String) {
        statusHandler?.invoke(msg)
    }

    /** Forwards progress only when the whole percentage changes. */
    private class ProgressReporter(private val total: Long) {
        private var lastPercent = -1
        fun report(done: Long) {
            if (total <= 0) return
            val percent = (done * 100 / total).toInt()
            if (percent != lastPercent) {
                lastPercent = percent
                progressHandler?.invoke(done.toDouble() / total)
            }
        }
    }

    /** Per-address lockout after repeated wrong PINs (same rules as the Mac). */
    private class AuthThrottle {
        private val state = HashMap<String, LongArray>()  // failures, lockedUntil, lastFailure

        @Synchronized
        fun isLocked(addr: String) = (state[addr]?.get(1) ?: 0L) > SystemClock.elapsedRealtime()

        @Synchronized
        fun failure(addr: String) {
            val now = SystemClock.elapsedRealtime()
            state.entries.removeAll { it.value[1] < now && now - it.value[2] > 30 * 60_000L }
            val failures = (state[addr]?.get(0) ?: 0L) + 1
            val lock = if (failures > 3) minOf(10_000L shl minOf((failures - 4).toInt(), 10), 15 * 60_000L) else 0L
            state[addr] = longArrayOf(failures, now + lock, now)
        }

        @Synchronized
        fun success(addr: String) {
            state.remove(addr)
        }
    }
}
