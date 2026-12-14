package com.nothing.airshare

import android.app.Activity
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.widget.Toast

/**
 * Invisible activity behind the notification's "Send clipboard" action and the
 * "Send to Mac" entry in the text-selection menu.
 *
 * Android 10+ only lets the app that has focus read the clipboard, so a
 * background service can't notice copies made elsewhere. Without ADB this is the
 * reliable way to send the phone's clipboard: for a moment we *are* the focused
 * app, read it, send it and disappear.
 */
class ClipboardSendActivity : Activity() {
    private var handled = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val selected = when (intent?.action) {
            Intent.ACTION_PROCESS_TEXT -> intent.getCharSequenceExtra(Intent.EXTRA_PROCESS_TEXT)?.toString()
            Intent.ACTION_SEND -> intent.getStringExtra(Intent.EXTRA_TEXT)
            else -> null
        }
        if (selected != null) {
            handled = true
            send(selected)
            finish()
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus || handled) return
        handled = true
        val clip = (getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).primaryClip
        if (PhoneClipboard.isSensitive(clip)) {
            toast("That clip is marked sensitive, so it wasn't sent")
        } else {
            send(PhoneClipboard.textOf(clip))
        }
        finish()
    }

    private fun send(text: String?) {
        when {
            text.isNullOrEmpty() -> toast("Nothing to send — the clipboard has no text")
            !Prefs.clipSync(this) -> toast("Clipboard Sync is off in Settings")
            PhoneClipboard.onLocalText(this, text, force = true) -> toast("Sent to your Mac")
            else -> toast("Mac not connected — it will get this when it reconnects")
        }
    }

    private fun toast(msg: String) = Toast.makeText(applicationContext, msg, Toast.LENGTH_SHORT).show()
}
