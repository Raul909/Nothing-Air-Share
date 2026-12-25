package com.nothing.airshare

import android.Manifest
import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.widget.Button
import android.widget.GridLayout
import android.widget.LinearLayout
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
import androidx.core.content.ContextCompat
import androidx.core.content.IntentCompat
import androidx.core.content.res.ResourcesCompat
import androidx.core.view.GravityCompat
import androidx.core.view.setPadding
import androidx.drawerlayout.widget.DrawerLayout
import com.nothing.airshare.databinding.ActivityMainBinding

class MainActivity : AppCompatActivity() {
    private lateinit var binding: ActivityMainBinding
    private var lastDeviceListSignature: String? = null
    private var isClipboardExpanded = false
    private lateinit var clipboard: ClipboardManager
    /** Transfer prompts are only shown as dialogs while we're actually visible. */
    @Volatile private var visible = false
    /** Target of the drawer's SEND button while the file picker is open. */
    private var deviceTarget: Triple<String, Int, String>? = null
    private val clipboardListener = ClipboardManager.OnPrimaryClipChangedListener { updateClipboardUI() }

    private val handler = Handler(Looper.getMainLooper())
    /** Keeps the drawer's list (nearby devices, queued files) fresh while it's open. */
    private val refreshDrawerRunnable = object : Runnable {
        override fun run() {
            updateDeviceListUI()
            handler.postDelayed(this, 1000)
        }
    }

    // Notification permission (Android 13+) — needed so the keep-alive foreground
    // service and the incoming-file prompts can show. Restart the service once resolved.
    private val notifPermLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { _ ->
        SyncService.start(this)
    }

    private val pickForMac = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        if (uris.isNotEmpty()) FileTransferService.sendToMac(this, uris)
    }

    private val pickForDevice = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        val target = deviceTarget
        if (target != null && uris.isNotEmpty()) {
            FileTransferService.sendToDevice(this, uris, target.first, target.second, target.third)
        }
    }

    // UI callbacks handed to the long-lived service singletons. Kept as fields so
    // onDestroy can detach exactly these (and not a newer Activity's).
    private val connectionUiListener: (MacSession.Status) -> Unit = { showConnectionStatus(it) }
    private val devicesUiListener: () -> Unit = { runOnUiThread { updateDeviceListUI() } }
    private val progressUiHandler: (Double) -> Unit = { progress ->
        runOnUiThread {
            binding.progressBarTransfer.visibility = if (progress >= 1.0) View.GONE else View.VISIBLE
            binding.progressBarTransfer.progress = (progress * 100).toInt()
        }
    }
    private val statusUiHandler: (String) -> Unit = { msg -> runOnUiThread { binding.tvStatus.text = msg } }
    /** Open Accept/Decline dialogs by transfer id, so a dialog cut short can become a notification. */
    private val approvalDialogs = HashMap<Int, AlertDialog>()
    private val approvalUi: (Int, String, String, Long) -> Boolean = { id, sender, fileName, size ->
        if (!visible) {
            false  // the service shows a notification instead
        } else {
            runOnUiThread {
                // A dialog on a finished Activity throws BadTokenException.
                if (isFinishing || isDestroyed) {
                    FileTransferService.moveApprovalToNotification(id)
                    return@runOnUiThread
                }
                val dialog = AlertDialog.Builder(this)
                    .setTitle("Incoming File Share")
                    .setMessage("Accept '$fileName' (${formatFileSize(size)}) from $sender?")
                    .setPositiveButton("Accept") { _, _ -> approvalDialogs.remove(id); FileTransferService.resolveApproval(id, true) }
                    .setNegativeButton("Decline") { _, _ -> approvalDialogs.remove(id); FileTransferService.resolveApproval(id, false) }
                    .setCancelable(false)
                    .show()
                dialog.window?.decorView?.let { TextScale.apply(it) }
                approvalDialogs[id] = dialog
                handler.postDelayed({ if (approvalDialogs.remove(id) != null && dialog.isShowing) dialog.dismiss() }, 120_000)
            }
            true
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        // Apply theme before inflating views to avoid recreation flicker
        AppCompatDelegate.setDefaultNightMode(nightMode(Prefs.of(this).getString(Prefs.KEY_THEME, "system")))

        super.onCreate(savedInstanceState)
        Power.init(this)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)
        supportActionBar?.hide()

        clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        clipboard.addPrimaryClipChangedListener(clipboardListener)

        // A share that started this Activity is handled once — not again when the
        // Activity is recreated on rotation (that used to queue the file twice).
        if (savedInstanceState == null) handleSendIntent(intent)

        ensureBackgroundPermissions()
        SyncService.start(this)

        // Networking lives in SyncService; this screen only observes it.
        SyncService.devicesChanged = devicesUiListener
        MacSession.statusListener = connectionUiListener
        FileTransferService.progressHandler = progressUiHandler
        FileTransferService.statusHandler = statusUiHandler
        FileTransferService.approvalUi = approvalUi
        showConnectionStatus(MacSession.status)
        updateClipboardUI()

        binding.btnCopy.setOnClickListener {
            val text = binding.etInput.text.toString()
            if (text.isNotEmpty()) {
                clipboard.setPrimaryClip(ClipData.newPlainText("Nothing AirShare", text))
                val sent = PhoneClipboard.onLocalText(this, text, force = true)
                Toast.makeText(this, if (sent) "Copied and sent to your Mac" else "Copied (Mac not connected)", Toast.LENGTH_SHORT).show()
                binding.etInput.setText("")
            }
        }

        binding.btnPaste.setOnClickListener {
            val text = PhoneClipboard.textOf(clipboard.primaryClip)
            binding.tvStatus.text = text ?: "Clipboard Empty"
        }

        // --- Drawer ---
        val drawerLayout = binding.root
        binding.btnMenu.setOnClickListener { drawerLayout.openDrawer(GravityCompat.START) }
        drawerLayout.addDrawerListener(object : DrawerLayout.SimpleDrawerListener() {
            override fun onDrawerStateChanged(newState: Int) {
                if (newState != DrawerLayout.STATE_IDLE) updateDeviceListUI()  // current before it slides in
                refreshDrawerWhileOpen()
            }
        })
        binding.tvDeviceName.text = Build.MODEL
        val version = "v${appVersion()}"
        binding.tvAboutVersion.text = version
        binding.tvDrawerVersion.text = version

        loadSettingsIntoForm()
        applyTextSettings()

        binding.drawerSettings.setOnClickListener {
            drawerLayout.closeDrawer(GravityCompat.START)
            openSettings()
        }
        // "Aa" in the toolbar: straight to Text size, at the top of Settings.
        binding.btnTextSize.setOnClickListener { openSettings() }
        binding.drawerAbout.setOnClickListener {
            drawerLayout.closeDrawer(GravityCompat.START)
            binding.overlayAbout.visibility = View.VISIBLE
        }

        // --- Settings ---
        binding.btnBackSettings.setOnClickListener { binding.overlaySettings.visibility = View.GONE }
        binding.switchDndSync.setOnCheckedChangeListener { _, checked ->
            if (checked && !DndSync.hasAccess(this)) {
                Toast.makeText(this, "Allow Do Not Disturb access for Nothing AirShare", Toast.LENGTH_LONG).show()
                try {
                    startActivity(Intent(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS))
                } catch (e: Exception) {
                    Toast.makeText(this, "Couldn't open Do Not Disturb settings", Toast.LENGTH_SHORT).show()
                }
            }
        }
        binding.btnSaveSettings.setOnClickListener { saveSettings() }
        setupTextSizeControls()
        binding.btnBackAbout.setOnClickListener { binding.overlayAbout.visibility = View.GONE }

        // --- Cards ---
        binding.cardSendFiles.setOnClickListener {
            // Straight to the Mac when it's connected (Wi-Fi or ADB), otherwise
            // queued until it reconnects.
            pickForMac.launch("*/*")
        }
        binding.cardClipboard.setOnClickListener {
            if (!Prefs.clipSync(this)) {
                Toast.makeText(this, "Clipboard Sync plugin is disabled in Settings", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            isClipboardExpanded = !isClipboardExpanded
            binding.panelClipboard.visibility = if (isClipboardExpanded) View.VISIBLE else View.GONE
            binding.cardClipboard.background = ContextCompat.getDrawable(this,
                if (isClipboardExpanded) R.drawable.card_bg_active else R.drawable.card_bg)
        }
        binding.cardRemoteInput.setOnClickListener {
            if (Prefs.of(this).getBoolean(Prefs.KEY_REMOTE_INPUT, true)) {
                showTrackpad(true)
            } else {
                Toast.makeText(this, "Remote Trackpad plugin is disabled in Settings", Toast.LENGTH_SHORT).show()
            }
        }
        binding.cardMedia.setOnClickListener { binding.overlayMedia.visibility = View.VISIBLE }
        binding.btnBackTrackpad.setOnClickListener { showTrackpad(false) }
        binding.btnBackMedia.setOnClickListener { binding.overlayMedia.visibility = View.GONE }

        setupTrackpadGestures()

        binding.btnPlayPause.setOnClickListener { MacSession.sendMediaKey("play_pause") }
        binding.btnPrev.setOnClickListener { MacSession.sendMediaKey("prev") }
        binding.btnNext.setOnClickListener { MacSession.sendMediaKey("next") }
        binding.btnVolDown.setOnClickListener { MacSession.sendMediaKey("vol_down") }
        binding.btnMute.setOnClickListener { MacSession.sendMediaKey("mute") }
        binding.btnVolUp.setOnClickListener { MacSession.sendMediaKey("vol_up") }

        binding.btnWirelessDebugging.setOnClickListener {
            try {
                startActivity(Intent("android.settings.WIFI_ADB_SETTINGS"))
            } catch (e: Exception) {
                try {
                    startActivity(Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS))
                    Toast.makeText(this, "Wireless Debugging settings not found. Opening Developer Options.", Toast.LENGTH_LONG).show()
                } catch (ex: Exception) {
                    Toast.makeText(this, "Failed to open developer settings: ${ex.message}", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleSendIntent(intent)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val drawerLayout = binding.root
        when {
            binding.overlayTrackpad.visibility == View.VISIBLE -> showTrackpad(false)
            binding.overlayMedia.visibility == View.VISIBLE -> binding.overlayMedia.visibility = View.GONE
            binding.overlaySettings.visibility == View.VISIBLE -> binding.overlaySettings.visibility = View.GONE
            binding.overlayAbout.visibility == View.VISIBLE -> binding.overlayAbout.visibility = View.GONE
            drawerLayout.isDrawerOpen(GravityCompat.START) -> drawerLayout.closeDrawer(GravityCompat.START)
            else -> @Suppress("DEPRECATION") super.onBackPressed()
        }
    }

    /**
     * Android 10+ only lets the focused app read the clipboard, so whatever was
     * copied while we were in the background is picked up now. Its age goes along,
     * so an old copy can't overwrite something newer on the Mac.
     */
    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus) return
        val clip = try { clipboard.primaryClip } catch (e: Exception) { null }
        if (clip != null && !PhoneClipboard.isOwnClip(this, clip)) {
            PhoneClipboard.textOf(clip)?.let {
                PhoneClipboard.onLocalText(this, it, PhoneClipboard.isSensitive(clip), ageMs = PhoneClipboard.ageOf(clip))
            }
        }
        updateClipboardUI()
    }

    private fun handleSendIntent(intent: Intent?) {
        intent ?: return
        when (intent.action) {
            Intent.ACTION_SEND -> {
                val uri = IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java)
                if (uri != null) {
                    FileTransferService.sendToMac(this, listOf(uri))
                    Toast.makeText(this, "Sending to your Mac…", Toast.LENGTH_SHORT).show()
                } else {
                    intent.getStringExtra(Intent.EXTRA_TEXT)?.let { text ->
                        clipboard.setPrimaryClip(ClipData.newPlainText("Shared Text", text))
                        val sent = PhoneClipboard.onLocalText(this, text, force = true)
                        Toast.makeText(this, if (sent) "Sent to your Mac's clipboard" else "Copied — it will reach your Mac when it reconnects", Toast.LENGTH_SHORT).show()
                    }
                }
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val uris = IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java)
                if (!uris.isNullOrEmpty()) {
                    FileTransferService.sendToMac(this, uris)
                    Toast.makeText(this, "Sending ${uris.size} files to your Mac…", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    // ── Settings ─────────────────────────────────────────────────────────────

    private fun loadSettingsIntoForm() {
        val prefs = Prefs.of(this)
        binding.etMacIp.setText(prefs.getString(Prefs.KEY_MAC_IP, "") ?: "")
        binding.etMacPort.setText((Prefs.manualMac(this)?.second ?: Prefs.MAC_PORT).toString())
        binding.etLocalPort.setText(Prefs.localPort(this).toString())
        binding.etSecurityPin.setText(Prefs.pin(this))
        binding.switchClipboardSync.isChecked = Prefs.clipSync(this)
        binding.switchFindPhone.isChecked = Prefs.findPhone(this)
        binding.switchDndSync.isChecked = Prefs.dndSync(this)
        binding.switchRemoteInput.isChecked = prefs.getBoolean(Prefs.KEY_REMOTE_INPUT, true)
        val step = Prefs.textSizeStep(this)
        binding.seekTextSize.progress = step
        showTextSizeLabel(step)
        binding.switchEasyFont.isChecked = Prefs.easyFont(this)
        when (prefs.getString(Prefs.KEY_THEME, "system")) {
            "light" -> binding.rbThemeLight.isChecked = true
            "dark" -> binding.rbThemeDark.isChecked = true
            else -> binding.rbThemeSystem.isChecked = true
        }
    }

    private fun saveSettings() {
        val prefs = Prefs.of(this)
        val macIp = binding.etMacIp.text.toString().trim()
        val macPort = binding.etMacPort.text.toString().trim().toIntOrNull()?.takeIf { it in 1..65535 } ?: Prefs.MAC_PORT
        val localPort = binding.etLocalPort.text.toString().trim().toIntOrNull()?.takeIf { it in 1024..65535 } ?: Prefs.MAC_PORT
        val pin = binding.etSecurityPin.text.toString().trim()
        if (pin.length > Prefs.MAX_PIN_LENGTH) {
            Toast.makeText(this, "PIN is too long", Toast.LENGTH_SHORT).show()
            return
        }
        val theme = when (binding.rgTheme.checkedRadioButtonId) {
            R.id.rbThemeLight -> "light"
            R.id.rbThemeDark -> "dark"
            else -> "system"
        }

        val oldPin = Prefs.pin(this)
        val oldManual = Prefs.manualMac(this)
        val oldClipSync = Prefs.clipSync(this)
        val oldLocalPort = Prefs.localPort(this)

        prefs.edit()
            .putString(Prefs.KEY_MAC_IP, macIp)
            .putInt(Prefs.KEY_MAC_PORT, macPort)
            .putInt(Prefs.KEY_LOCAL_PORT, localPort)
            .putString(Prefs.KEY_PIN, pin)
            .putBoolean(Prefs.KEY_CLIP_SYNC, binding.switchClipboardSync.isChecked)
            .putBoolean(Prefs.KEY_FIND_PHONE, binding.switchFindPhone.isChecked)
            .putBoolean(Prefs.KEY_DND_SYNC, binding.switchDndSync.isChecked)
            .putBoolean(Prefs.KEY_REMOTE_INPUT, binding.switchRemoteInput.isChecked)
            .putString(Prefs.KEY_THEME, theme)
            .commit()  // read back right away by the service threads below

        Prefs.writeClipSyncMarker(this)
        if (pin != oldPin || Prefs.manualMac(this) != oldManual) MacSession.restart()
        if (Prefs.clipSync(this) != oldClipSync) MacSession.sendPrefs(this)
        AppCompatDelegate.setDefaultNightMode(nightMode(theme))

        // The file server and NSD advertisement use the local port: restart the
        // service to apply a change (it re-reads the port when created).
        if (localPort != oldLocalPort) {
            stopService(Intent(this, SyncService::class.java))
            SyncService.start(this)
        }
        Toast.makeText(this, "Settings Saved Successfully", Toast.LENGTH_SHORT).show()
        binding.overlaySettings.visibility = View.GONE
    }

    private fun nightMode(theme: String?) = when (theme) {
        "light" -> AppCompatDelegate.MODE_NIGHT_NO
        "dark" -> AppCompatDelegate.MODE_NIGHT_YES
        else -> AppCompatDelegate.MODE_NIGHT_FOLLOW_SYSTEM
    }

    // ── Status ───────────────────────────────────────────────────────────────

    private fun showConnectionStatus(status: MacSession.Status) {
        val (label, detail) = when (status) {
            MacSession.Status.CONNECTED -> {
                val via = if (MacSession.currentTarget?.tunnel == true) "ADB" else "Wi-Fi"
                "CONNECTED" to "Connected to ${MacSession.macName ?: "your Mac"} via $via"
            }
            MacSession.Status.NOT_PAIRED -> "NOT PAIRED" to "Type the PIN from your Mac (menu bar dot → PIN) under ☰ → Settings, or connect over ADB"
            MacSession.Status.WRONG_PIN -> "WRONG PIN" to "Your Mac uses a different PIN — check ☰ → Settings → Pairing PIN"
            MacSession.Status.LOCKED_OUT -> "PLEASE WAIT" to "Too many wrong PINs; the Mac is pausing new attempts"
            MacSession.Status.MAC_OUTDATED -> "UPDATE MAC APP" to "Your Mac runs an older AirShare — install the latest Mac app"
            MacSession.Status.SEARCHING -> "SEARCHING" to "Looking for your Mac…"
        }
        binding.tvStatusLabel.text = label
        binding.tvStatus.text = detail
        val color = if (status == MacSession.Status.CONNECTED) R.color.status_green else R.color.nothing_red
        binding.statusDot.backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this, color))
    }

    private fun refreshDrawerWhileOpen() {
        handler.removeCallbacks(refreshDrawerRunnable)
        if (visible && binding.root.isDrawerVisible(GravityCompat.START)) refreshDrawerRunnable.run()
    }

    private fun updateDeviceListUI() {
        val devices = SyncService.discoveredDevices
        val pendingFiles = Prefs.outboxDir(this)?.listFiles()?.filter { it.isFile && !it.name.startsWith(".") } ?: emptyList()

        // Polled every second while the drawer is open; only rebuild when something changed.
        val signature = devices.keys.sorted().joinToString("|") + "#" +
            pendingFiles.joinToString("|") { "${it.name}:${it.length()}" }
        if (signature == lastDeviceListSignature) return
        lastDeviceListSignature = signature

        binding.llDevicesContainer.removeAllViews()
        if (devices.isEmpty() && pendingFiles.isEmpty()) {
            // tvNoDevices is a shared view: detach it before re-adding.
            (binding.tvNoDevices.parent as? android.view.ViewGroup)?.removeView(binding.tvNoDevices)
            binding.llDevicesContainer.addView(binding.tvNoDevices)
            return
        }

        for ((name, device) in devices) {
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT)
                setPadding(8)
                gravity = Gravity.CENTER_VERTICAL
            }
            val label = TextView(this).apply {
                text = "${if (device.isMac) "💻" else "📱"} $name"
                setTextColor(ContextCompat.getColor(this@MainActivity, R.color.foreground))
                textSize = 14f
                typeface = ResourcesCompat.getFont(this@MainActivity, R.font.letteramono)
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
            val send = Button(this).apply {
                text = "SEND"
                backgroundTintList = ColorStateList.valueOf(getColor(R.color.nothing_red))
                setTextColor(0xFFFFFFFF.toInt())
                typeface = ResourcesCompat.getFont(this@MainActivity, R.font.ndot57)
                textSize = 12f
                setOnClickListener {
                    val host = device.host.hostAddress ?: return@setOnClickListener
                    deviceTarget = Triple(host, device.port, name)
                    pickForDevice.launch("*/*")
                }
            }
            row.addView(label)
            row.addView(send)
            TextScale.apply(row)
            binding.llDevicesContainer.addView(row)
        }

        for (file in pendingFiles) {
            val label = TextView(this).apply {
                text = "📤 ${file.name} (${formatFileSize(file.length())}) [waiting for Mac]"
                setTextColor(ContextCompat.getColor(this@MainActivity, R.color.text_secondary))
                textSize = 13f
                typeface = ResourcesCompat.getFont(this@MainActivity, R.font.letteramono)
                setPadding(8)
            }
            TextScale.apply(label)
            binding.llDevicesContainer.addView(label)
        }
    }

    private fun formatFileSize(size: Long): String {
        if (size <= 0) return "0 B"
        val units = arrayOf("B", "KB", "MB", "GB", "TB")
        val group = (Math.log10(size.toDouble()) / Math.log10(1024.0)).toInt().coerceIn(0, units.size - 1)
        return String.format("%.1f %s", size / Math.pow(1024.0, group.toDouble()), units[group])
    }

    private fun updateClipboardUI() {
        if (MacSession.status != MacSession.Status.CONNECTED) return  // keep the pairing hint visible
        val text = try { PhoneClipboard.textOf(clipboard.primaryClip) } catch (e: Exception) { null }
        if (text != null) {
            val display = if (text.length > 40) "${text.take(37)}..." else text
            binding.tvStatus.text = "Clipboard: $display"
        }
    }

    // ── Text size & Easy-to-read font ────────────────────────────────────────

    private fun openSettings() {
        loadSettingsIntoForm()
        binding.svSettings.scrollTo(0, 0)
        binding.overlaySettings.visibility = View.VISIBLE
    }

    /** Text size and font change live (no Save needed) so their effect is visible at once. */
    private fun setupTextSizeControls() {
        // Plain letters for the text-size controls, whatever the theme's font
        // (the theme's dot-matrix default would win over the layout's fontFamily).
        val plain = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        for (v in listOf(binding.btnTextSize, binding.btnTextSmaller, binding.btnTextLarger)) v.typeface = plain
        binding.seekTextSize.max = TextScale.STEPS.lastIndex
        binding.seekTextSize.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            private var dragging = false
            override fun onProgressChanged(bar: SeekBar, progress: Int, fromUser: Boolean) {
                if (!fromUser) return
                showTextSizeLabel(progress)
                // While dragging only the label changes, so the slider doesn't
                // move under the finger; taps and accessibility actions apply at once.
                if (!dragging) setTextSizeStep(progress)
            }
            override fun onStartTrackingTouch(bar: SeekBar) { dragging = true }
            override fun onStopTrackingTouch(bar: SeekBar) {
                dragging = false
                setTextSizeStep(bar.progress)
            }
        })
        binding.btnTextSmaller.setOnClickListener { setTextSizeStep(Prefs.textSizeStep(this) - 1) }
        binding.btnTextLarger.setOnClickListener { setTextSizeStep(Prefs.textSizeStep(this) + 1) }
        binding.switchEasyFont.setOnCheckedChangeListener { _, checked ->
            if (checked == Prefs.easyFont(this)) return@setOnCheckedChangeListener
            Prefs.of(this).edit().putBoolean(Prefs.KEY_EASY_FONT, checked).apply()
            applyTextSettings()
        }
    }

    private fun setTextSizeStep(requested: Int) {
        val step = requested.coerceIn(0, TextScale.STEPS.lastIndex)
        binding.seekTextSize.progress = step
        showTextSizeLabel(step)
        if (step == Prefs.textSizeStep(this) && Prefs.of(this).contains(Prefs.KEY_TEXT_SIZE)) return
        Prefs.of(this).edit().putInt(Prefs.KEY_TEXT_SIZE, step).apply()
        applyTextSettings()
    }

    private fun showTextSizeLabel(step: Int) {
        val label = TextScale.label(step)
        binding.tvTextSizeValue.text = label
        binding.btnTextSmaller.isEnabled = step > 0
        binding.btnTextLarger.isEnabled = step < TextScale.STEPS.lastIndex
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) binding.seekTextSize.stateDescription = label
    }

    private fun applyTextSettings() {
        TextScale.apply(binding.root)
        applyCardColumns(TextScale.combined(this) >= TextScale.SINGLE_COLUMN_FROM)
    }

    /** One card per row once the text is large, so titles aren't squeezed into half the width. */
    private fun applyCardColumns(single: Boolean) {
        val grid = binding.gridCards
        val columns = if (single) 1 else 2
        if (grid.columnCount == columns) return
        val minHeight = resources.getDimensionPixelSize(if (single) R.dimen.card_min_height_single else R.dimen.card_min_height)
        for (i in 0 until grid.childCount) {
            val card = grid.getChildAt(i)
            // GridLayout writes the cells it picked back into the params; reset them
            // so it can place the cards again for the new column count.
            val lp = card.layoutParams as GridLayout.LayoutParams
            lp.rowSpec = GridLayout.spec(GridLayout.UNDEFINED)
            lp.columnSpec = GridLayout.spec(GridLayout.UNDEFINED, 1f)
            card.layoutParams = lp
            card.minimumHeight = minHeight
        }
        grid.columnCount = columns
    }

    private fun appVersion(): String = try {
        packageManager.getPackageInfo(packageName, 0).versionName ?: "?"
    } catch (e: Exception) { "?" }

    // ---------------------------------------------------------------------------------
    // Trackpad — MacBook-style multi-touch. Tap = left click, two-finger tap = right
    // click, two-finger drag = scroll, double-tap-then-drag = click-and-drag, all with
    // haptics. Pointer acceleration is applied on the Mac side so raw deltas stay small.
    // ---------------------------------------------------------------------------------

    private var pendingDx = 0f
    private var pendingDy = 0f
    private var pendingScroll = false
    private var flushScheduled = false
    private var lastDeltaSendTime = 0L
    private val COALESCE_MS = 12L

    private val vibrator: Vibrator? by lazy {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                (getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as? VibratorManager)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION") getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            }
        } catch (e: Exception) { null }
    }

    private fun hapticTick(ms: Long = 12L) {
        val v = vibrator ?: return
        if (!v.hasVibrator()) return
        try {
            v.vibrate(VibrationEffect.createOneShot(ms, VibrationEffect.DEFAULT_AMPLITUDE))
        } catch (_: Exception) {}
    }

    private fun showTrackpad(show: Boolean) {
        binding.overlayTrackpad.visibility = if (show) View.VISIBLE else View.GONE
        Power.lowLatencyWifi(show)
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun setupTrackpadGestures() {
        val touchSlop = ViewConfiguration.get(this).scaledTouchSlop
        val tapTimeout = 260L
        val doubleTapWindow = ViewConfiguration.getDoubleTapTimeout().toLong()

        var downX = 0f; var downY = 0f
        var lastX = 0f; var lastY = 0f
        var downTime = 0L
        var movedBeyondSlop = false

        var isTwoFinger = false
        var twoFingerLastX = 0f; var twoFingerLastY = 0f
        var twoFingerMoved = false

        var lastTapUpTime = 0L
        var lastTapUpX = 0f; var lastTapUpY = 0f
        var armedForDragTap = false
        var isDragging = false

        fun centroid(e: MotionEvent, axisX: Boolean): Float {
            var sum = 0f
            for (i in 0 until e.pointerCount) sum += if (axisX) e.getX(i) else e.getY(i)
            return sum / e.pointerCount
        }

        var maxPointers = 1

        val gestureDetector = android.view.GestureDetector(this, object : android.view.GestureDetector.SimpleOnGestureListener() {
            override fun onFling(e1: MotionEvent?, e2: MotionEvent, velocityX: Float, velocityY: Float): Boolean {
                if (maxPointers == 2 || maxPointers == 3) {
                    if (Math.abs(velocityX) > Math.abs(velocityY)) {
                        if (velocityX > 1500) MacSession.sendMediaKey(if (maxPointers == 2) "browser_back" else "space_left")
                        else if (velocityX < -1500) MacSession.sendMediaKey(if (maxPointers == 2) "browser_forward" else "space_right")
                    } else if (maxPointers == 3) {
                        if (velocityY > 1500) MacSession.sendMediaKey("app_expose")
                        else if (velocityY < -1500) MacSession.sendMediaKey("mission_control")
                    }
                    return true
                }
                return false
            }
        })

        binding.trackpadSurface.setOnTouchListener { _, event ->
            gestureDetector.onTouchEvent(event)

            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    maxPointers = 1
                    downX = event.x; downY = event.y
                    lastX = event.x; lastY = event.y
                    downTime = System.currentTimeMillis()
                    movedBeyondSlop = false
                    isTwoFinger = false
                    twoFingerMoved = false
                    armedForDragTap = (downTime - lastTapUpTime) <= doubleTapWindow &&
                        Math.hypot((event.x - lastTapUpX).toDouble(), (event.y - lastTapUpY).toDouble()) <= touchSlop * 3
                    binding.trackpadCursor.x = event.x - 12f
                    binding.trackpadCursor.y = event.y - 12f
                    binding.trackpadCursor.visibility = View.VISIBLE
                }

                MotionEvent.ACTION_POINTER_DOWN -> {
                    maxPointers = Math.max(maxPointers, event.pointerCount)
                    isTwoFinger = true
                    twoFingerMoved = false
                    twoFingerLastX = centroid(event, true)
                    twoFingerLastY = centroid(event, false)
                    binding.trackpadCursor.visibility = View.INVISIBLE
                    if (isDragging) { MacSession.sendMouseUp(); isDragging = false }
                }

                MotionEvent.ACTION_MOVE -> {
                    if (isTwoFinger && event.pointerCount >= 2) {
                        val cx = centroid(event, true); val cy = centroid(event, false)
                        val sdx = cx - twoFingerLastX; val sdy = cy - twoFingerLastY
                        twoFingerLastX = cx; twoFingerLastY = cy
                        if (Math.abs(sdx) > 0.5f || Math.abs(sdy) > 0.5f) {
                            if (Math.hypot((cx - downX).toDouble(), (cy - downY).toDouble()) > touchSlop) twoFingerMoved = true
                            queueDelta(true, sdx, sdy)
                        }
                    } else if (!isTwoFinger) {
                        val dx = event.x - lastX; val dy = event.y - lastY
                        lastX = event.x; lastY = event.y
                        if (!movedBeyondSlop &&
                            Math.hypot((event.x - downX).toDouble(), (event.y - downY).toDouble()) > touchSlop) {
                            movedBeyondSlop = true
                            if (armedForDragTap && !isDragging) {
                                MacSession.sendMouseDown(); isDragging = true; hapticTick(18)
                            }
                        }
                        if (movedBeyondSlop) queueDelta(false, dx, dy)
                        binding.trackpadCursor.x = event.x - 12f
                        binding.trackpadCursor.y = event.y - 12f
                    }
                }

                MotionEvent.ACTION_UP -> {
                    binding.trackpadCursor.visibility = View.INVISIBLE
                    handler.post { flushDeltaNow() }
                    val duration = System.currentTimeMillis() - downTime
                    if (isDragging) {
                        MacSession.sendMouseUp(); isDragging = false; hapticTick(14)
                    } else if (isTwoFinger) {
                        if (!twoFingerMoved && duration < tapTimeout) { MacSession.sendMouseRightClick(); hapticTick(16) }
                    } else if (!movedBeyondSlop && duration < tapTimeout) {
                        MacSession.sendMouseClick(); hapticTick(12)
                        lastTapUpTime = System.currentTimeMillis()
                        lastTapUpX = event.x; lastTapUpY = event.y
                    }
                    armedForDragTap = false
                }

                MotionEvent.ACTION_CANCEL -> {
                    binding.trackpadCursor.visibility = View.INVISIBLE
                    if (isDragging) { MacSession.sendMouseUp(); isDragging = false }
                    armedForDragTap = false
                }
            }
            true
        }
    }

    private fun queueDelta(scroll: Boolean, dx: Float, dy: Float) {
        handler.post {
            if (pendingScroll != scroll) {
                flushDeltaNow()
                pendingScroll = scroll
            }
            pendingDx += dx
            pendingDy += dy
            if (!flushScheduled) {
                flushScheduled = true
                val now = System.currentTimeMillis()
                val wait = (COALESCE_MS - (now - lastDeltaSendTime)).coerceIn(0L, COALESCE_MS)
                handler.postDelayed({ flushDeltaNow() }, wait)
            }
        }
    }

    private fun flushDeltaNow() {
        flushScheduled = false
        val dx = pendingDx; val dy = pendingDy
        pendingDx = 0f; pendingDy = 0f
        if (dx == 0f && dy == 0f) return
        lastDeltaSendTime = System.currentTimeMillis()
        MacSession.sendDelta(pendingScroll, dx, dy)
    }

    private fun ensureBackgroundPermissions() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        val prefs = Prefs.of(this)
        if (!prefs.getBoolean("asked_batt_opt", false)) {
            prefs.edit().putBoolean("asked_batt_opt", true).apply()
            requestBatteryOptimizationExemption()
        }
    }

    @SuppressLint("BatteryLife")
    private fun requestBatteryOptimizationExemption() {
        try {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            if (!pm.isIgnoringBatteryOptimizations(packageName)) {
                startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                    data = Uri.parse("package:$packageName")
                })
            }
        } catch (e: Exception) {
            android.util.Log.e("MainActivity", "Battery optimization request failed: ${e.message}")
        }
    }

    override fun onResume() {
        super.onResume()
        visible = true
        lastDeviceListSignature = null
        refreshDrawerWhileOpen()
        SyncService.setUiVisible(true)
        if (binding.overlayTrackpad.visibility == View.VISIBLE) Power.lowLatencyWifi(true)
        showConnectionStatus(MacSession.status)
        if (!MacSession.isConnected) MacSession.reconnectNow()
        // A natural moment to retry files the Mac didn't answer about earlier.
        if (MacSession.isConnected && !MacSession.macHasAdb) FileTransferService.drainOutbox(this)
    }

    override fun onPause() {
        super.onPause()
        visible = false
        SyncService.setUiVisible(false)
        Power.lowLatencyWifi(false)
        handler.removeCallbacks(refreshDrawerRunnable)
    }

    override fun onDestroy() {
        super.onDestroy()
        // Transfers still waiting for an answer move to a notification.
        for ((id, dialog) in approvalDialogs) {
            if (dialog.isShowing) dialog.dismiss()
            FileTransferService.moveApprovalToNotification(id)
        }
        approvalDialogs.clear()
        handler.removeCallbacks(refreshDrawerRunnable)
        clipboard.removePrimaryClipChangedListener(clipboardListener)
        // Networking keeps running in SyncService; detach this Activity's UI
        // callbacks so it can be collected and prompts fall back to notifications.
        if (SyncService.devicesChanged === devicesUiListener) SyncService.devicesChanged = null
        if (MacSession.statusListener === connectionUiListener) MacSession.statusListener = null
        if (FileTransferService.progressHandler === progressUiHandler) FileTransferService.progressHandler = null
        if (FileTransferService.statusHandler === statusUiHandler) FileTransferService.statusHandler = null
        if (FileTransferService.approvalUi === approvalUi) FileTransferService.approvalUi = null
    }
}
