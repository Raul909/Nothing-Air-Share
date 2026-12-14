package com.nothing.airshare

import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Accept / Decline buttons on the incoming-file notification. Not exported. */
class TransferActionReceiver : BroadcastReceiver() {
    companion object {
        const val ACTION_ACCEPT = "com.nothing.airshare.TRANSFER_ACCEPT"
        const val ACTION_DECLINE = "com.nothing.airshare.TRANSFER_DECLINE"
        const val EXTRA_ID = "id"
        const val NOTIFICATION_TAG = "transfer"
    }

    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.getIntExtra(EXTRA_ID, -1)
        if (id < 0) return
        FileTransferService.resolveApproval(id, intent.action == ACTION_ACCEPT)
        context.getSystemService(NotificationManager::class.java)?.cancel(NOTIFICATION_TAG, id)
    }
}
