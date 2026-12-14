package com.nothing.airshare

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.util.Log
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import java.net.InetAddress
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

/**
 * Foreground service that keeps sync alive when the app is backgrounded or
 * closed. It owns NSD discovery, the file-transfer server, the [MacSession], and
 * the clipboard, battery and DND bridges.
 */
class SyncService : Service(), NsdHelper.NsdListener {
    data class Device(val host: InetAddress, val port: Int, val isMac: Boolean)

    private lateinit var nsdHelper: NsdHelper
    private var clipboard: ClipboardManager? = null
    private var clipListener: ClipboardManager.OnPrimaryClipChangedListener? = null
    private var batteryReceiver: BroadcastReceiver? = null
    private var dndReceiver: BroadcastReceiver? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    @Volatile private var discoveryNetwork: Network? = null

    private val mainHandler = Handler(Looper.getMainLooper())
    @Volatile private var batteryPct = -1
    @Volatile private var batteryCharging = false
    @Volatile private var lastBatterySend = 0L
    private val sendBatteryRunnable = Runnable { sendBatteryNow() }
    private val restartDiscoveryRunnable = Runnable { nsdHelper.restartDiscovery() }
    private val resultIds = AtomicInteger(5000)

    companion object {
        const val TAG = "SyncService"
        const val CHANNEL_ID = "nothing_airshare_sync"
        const val TRANSFER_CHANNEL_ID = "nothing_airshare_transfers"
        const val NOTIF_ID = 42
        private const val BATTERY_MIN_INTERVAL_MS = 30_000L

        /** Devices discovered on the LAN, shared with the UI. */
        val discoveredDevices = ConcurrentHashMap<String, Device>()
        /** Invoked (on any thread) whenever the discovered-device set changes. */
        @Volatile var devicesChanged: (() -> Unit)? = null

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, SyncService::class.java))
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannels()

        Prefs.writeClipSyncMarker(this)
        Prefs.writeDeviceIdMarker(this)
        Prefs.outboxDir(this)?.mkdirs()  // created by us, not by the ADB shell
        Prefs.inboxDir(this)?.mkdirs()
        FileTransferService.recoverOutbox(this)

        // 1. File server
        val localPort = Prefs.localPort(this)
        FileTransferService.port = localPort
        FileTransferService.appContext = applicationContext
        FileTransferService.approvalNotifier = { id, sender, name, size -> postApproval(id, sender, name, size) }
        FileTransferService.approvalCancel = { id ->
            getSystemService(NotificationManager::class.java)?.cancel(TransferActionReceiver.NOTIFICATION_TAG, id)
        }
        FileTransferService.resultNotifier = { title, text -> postResult(title, text) }
        FileTransferService.startServer()

        // 2. Session to the Mac
        MacSession.init(this)
        MacSession.onConnected = { onMacConnected() }
        MacSession.onStatusChanged = { mainHandler.post { updateNotification() } }
        MacSession.onMacInfo = {
            mainHandler.post { updateNotification() }
            // No ADB on the Mac's side: nothing would ever pull the queue.
            if (MacSession.isConnected && !MacSession.macHasAdb) FileTransferService.drainOutbox(this)
        }
        MacSession.start()

        // 3. Discovery + advertising
        nsdHelper = NsdHelper(this, this)
        nsdHelper.registerService(localPort)
        discoveryNetwork = getSystemService(ConnectivityManager::class.java)?.activeNetwork
        nsdHelper.discoverServices()

        // 4. Bridges
        registerClipboardListener()
        registerBatteryReceiver()
        registerDndReceiver()

        // 5. Keep-alive
        acquireLocks()
        registerNetworkCallback()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC else 0
        ServiceCompat.startForeground(this, NOTIF_ID, buildNotification(), type)
        return START_STICKY
    }

    override fun onDestroy() {
        super.onDestroy()
        releaseLocks()
        mainHandler.removeCallbacks(sendBatteryRunnable)
        mainHandler.removeCallbacks(restartDiscoveryRunnable)
        networkCallback?.let { cb ->
            runCatching { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) }
        }
        MacSession.onConnected = null
        MacSession.onStatusChanged = null
        MacSession.onMacInfo = null
        FileTransferService.approvalNotifier = null
        FileTransferService.approvalCancel = null
        FileTransferService.resultNotifier = null
        clipListener?.let { clipboard?.removePrimaryClipChangedListener(it) }
        batteryReceiver?.let { runCatching { unregisterReceiver(it) } }
        dndReceiver?.let { runCatching { unregisterReceiver(it) } }
        nsdHelper.stop()
        discoveredDevices.clear()
        MacSession.stop()
        FileTransferService.stopServer()
    }

    /** Runs on the session thread right after each handshake. */
    private fun onMacConnected() {
        sendBatteryNow()  // the menu bar shows it right away instead of after the next change
        PhoneClipboard.onLinkUp()
        if (Prefs.dndSync(this)) MacSession.sendDnd(DndSync.currentlyOn(this))  // baseline, not announced
    }

    // ── Discovery ────────────────────────────────────────────────────────────

    override fun onDeviceDiscovered(name: String, host: InetAddress, port: Int, isMac: Boolean) {
        discoveredDevices[name] = Device(host, port, isMac)
        devicesChanged?.invoke()
        if (isMac && !MacSession.isConnected) MacSession.reconnectNow()
    }

    override fun onDeviceRemoved(name: String) {
        discoveredDevices.remove(name)
        devicesChanged?.invoke()
    }

    // ── Bridges ──────────────────────────────────────────────────────────────

    /** Android only calls this while the app is in the foreground (10+); the ADB
     *  ShellBridge and the "Send clipboard" action cover the rest. */
    private fun registerClipboardListener() {
        val cb = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        clipboard = cb
        val listener = ClipboardManager.OnPrimaryClipChangedListener {
            val clip = try { cb.primaryClip } catch (e: Exception) { null }
            if (clip == null || PhoneClipboard.isOwnClip(this, clip)) return@OnPrimaryClipChangedListener
            val text = PhoneClipboard.textOf(clip) ?: return@OnPrimaryClipChangedListener
            PhoneClipboard.onLocalText(this, text, sensitive = PhoneClipboard.isSensitive(clip), ageMs = PhoneClipboard.ageOf(clip))
        }
        cb.addPrimaryClipChangedListener(listener)
        clipListener = listener
    }

    private fun registerBatteryReceiver() {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
                val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
                val pct = if (scale > 0) level * 100 / scale else -1
                val status = intent.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
                val charging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
                    status == BatteryManager.BATTERY_STATUS_FULL
                if (pct == batteryPct && charging == batteryCharging) return
                val pluggedChanged = charging != batteryCharging
                batteryPct = pct
                batteryCharging = charging
                // At most once / 30 s, always with a trailing send of the latest
                // value, and plug/unplug right away.
                mainHandler.removeCallbacks(sendBatteryRunnable)
                val wait = BATTERY_MIN_INTERVAL_MS - (System.currentTimeMillis() - lastBatterySend)
                if (pluggedChanged || wait <= 0) sendBatteryNow() else mainHandler.postDelayed(sendBatteryRunnable, wait)
            }
        }
        registerReceiver(receiver, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        batteryReceiver = receiver
    }

    private fun sendBatteryNow() {
        if (batteryPct !in 0..100) return
        lastBatterySend = System.currentTimeMillis()
        MacSession.sendBattery(batteryPct, batteryCharging)
    }

    /** Phone DND → Mac (shown as a notification there). */
    private fun registerDndReceiver() {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                val nm = getSystemService(NotificationManager::class.java) ?: return
                val filter = nm.currentInterruptionFilter
                if (Prefs.dndSync(this@SyncService) && DndSync.shouldReport(filter)) {
                    MacSession.sendDnd(DndSync.isOn(filter))
                }
            }
        }
        ContextCompat.registerReceiver(this, receiver,
            IntentFilter(NotificationManager.ACTION_INTERRUPTION_FILTER_CHANGED), ContextCompat.RECEIVER_NOT_EXPORTED)
        dndReceiver = receiver
    }

    /** Wi-Fi came back or changed: retry the Mac now and rediscover. */
    private fun registerNetworkCallback() {
        val cm = getSystemService(ConnectivityManager::class.java) ?: return
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                MacSession.reconnectNow()
                if (network != discoveryNetwork) {
                    discoveryNetwork = network
                    mainHandler.removeCallbacks(restartDiscoveryRunnable)
                    mainHandler.postDelayed(restartDiscoveryRunnable, 2000)
                }
            }
        }
        try {
            cm.registerDefaultNetworkCallback(cb)
            networkCallback = cb
        } catch (e: Exception) {
            Log.e(TAG, "Network callback registration failed: ${e.message}")
        }
    }

    // ── Keep-alive locks ─────────────────────────────────────────────────────

    private fun acquireLocks() {
        try {
            val wifiManager = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q)
                WifiManager.WIFI_MODE_FULL_LOW_LATENCY
            else
                @Suppress("DEPRECATION") WifiManager.WIFI_MODE_FULL_HIGH_PERF
            wifiLock = wifiManager.createWifiLock(mode, "NothingAirShare:wifi").apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to acquire Wi-Fi lock: ${e.message}")
        }
        try {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "NothingAirShare:sync").apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to acquire wake lock: ${e.message}")
        }
    }

    private fun releaseLocks() {
        try { wifiLock?.let { if (it.isHeld) it.release() } } catch (_: Exception) {}
        try { wakeLock?.let { if (it.isHeld) it.release() } } catch (_: Exception) {}
        wifiLock = null
        wakeLock = null
    }

    // ── Notifications ────────────────────────────────────────────────────────

    private fun createChannels() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(NotificationChannel(
            CHANNEL_ID, "Nothing AirShare Sync", NotificationManager.IMPORTANCE_LOW
        ).apply { description = "Keeps clipboard and file sync running" })
        nm.createNotificationChannel(NotificationChannel(
            TRANSFER_CHANNEL_ID, "Incoming files", NotificationManager.IMPORTANCE_HIGH
        ).apply { description = "Files sent from your Mac" })
    }

    private fun statusText(): String = when (MacSession.status) {
        MacSession.Status.CONNECTED -> {
            val via = if (MacSession.currentTarget?.tunnel == true) "ADB" else "Wi-Fi"
            "Connected to ${MacSession.macName ?: "your Mac"} via $via"
        }
        MacSession.Status.NOT_PAIRED -> "Not paired — enter your Mac's PIN in Settings"
        MacSession.Status.WRONG_PIN -> "Wrong PIN — check Settings → Security PIN"
        MacSession.Status.LOCKED_OUT -> "Too many wrong PINs — retrying shortly"
        MacSession.Status.MAC_OUTDATED -> "Update Nothing AirShare on your Mac (v2.11+)"
        MacSession.Status.SEARCHING -> "Looking for your Mac…"
    }

    private fun buildNotification(): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val sendClip = PendingIntent.getActivity(
            this, 1, Intent(this, ClipboardSendActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("Nothing AirShare")
            .setContentText(statusText())
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentIntent(open)
            .addAction(Notification.Action.Builder(null, "Send clipboard", sendClip).build())
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .build()
    }

    private fun updateNotification() {
        try {
            getSystemService(NotificationManager::class.java)?.notify(NOTIF_ID, buildNotification())
        } catch (e: Exception) {
            Log.e(TAG, "Couldn't update the notification: ${e.message}")
        }
    }

    private fun postApproval(id: Int, sender: String, name: String, size: Long) {
        fun action(label: String, actionName: String, requestCode: Int): Notification.Action {
            val intent = Intent(this, TransferActionReceiver::class.java)
                .setAction(actionName)
                .putExtra(TransferActionReceiver.EXTRA_ID, id)
            val pi = PendingIntent.getBroadcast(this, requestCode, intent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            return Notification.Action.Builder(null, label, pi).build()
        }
        val open = PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notification = Notification.Builder(this, TRANSFER_CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle("$sender wants to send you a file")
            .setContentText("$name (${formatSize(size)})")
            .setContentIntent(open)
            .addAction(action("Accept", TransferActionReceiver.ACTION_ACCEPT, id * 2))
            .addAction(action("Decline", TransferActionReceiver.ACTION_DECLINE, id * 2 + 1))
            .setTimeoutAfter(120_000)
            .setCategory(Notification.CATEGORY_MESSAGE)
            .build()
        try {
            getSystemService(NotificationManager::class.java)?.notify(TransferActionReceiver.NOTIFICATION_TAG, id, notification)
        } catch (e: Exception) {
            Log.e(TAG, "Couldn't show the approval notification: ${e.message}")
        }
    }

    private fun postResult(title: String, text: String) {
        val notification = Notification.Builder(this, TRANSFER_CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(title)
            .setContentText(text)
            .setAutoCancel(true)
            .setTimeoutAfter(60_000)
            .build()
        try {
            getSystemService(NotificationManager::class.java)?.notify("result", resultIds.incrementAndGet(), notification)
        } catch (_: Exception) {
        }
    }

    private fun formatSize(size: Long): String {
        if (size <= 0) return "0 B"
        val units = arrayOf("B", "KB", "MB", "GB", "TB")
        val group = (Math.log10(size.toDouble()) / Math.log10(1024.0)).toInt().coerceIn(0, units.size - 1)
        return String.format("%.1f %s", size / Math.pow(1024.0, group.toDouble()), units[group])
    }
}
