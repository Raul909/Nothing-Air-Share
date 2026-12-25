package com.nothing.airshare

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.SystemClock
import android.util.Log
import java.net.InetAddress

class NsdHelper(context: Context, private val listener: NsdListener) {
    private val nsdManager = context.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val serviceType = "_nothing-share._tcp."
    private var registrationListener: NsdManager.RegistrationListener? = null
    @Volatile private var discoveryListener: NsdManager.DiscoveryListener? = null
    private var registeredServiceName: String = "Nothing Phone Share"

    // Android resolves one service at a time.
    private val resolveQueue = ArrayDeque<NsdServiceInfo>()
    private var resolvingSince = 0L  // 0 = not resolving

    val isDiscovering: Boolean get() = discoveryListener != null

    interface NsdListener {
        fun onDeviceDiscovered(name: String, host: InetAddress, port: Int, isMac: Boolean)
        fun onDeviceRemoved(name: String)
    }

    fun registerService(port: Int) {
        val serviceInfo = NsdServiceInfo().apply {
            serviceName = "Nothing Phone Share"
            serviceType = this@NsdHelper.serviceType
            setPort(port)
            // The Mac tells phones from Macs by this, not by guessing from the name.
            setAttribute("role", "phone")
            setAttribute("proto", "2")
        }

        registrationListener = object : NsdManager.RegistrationListener {
            override fun onServiceRegistered(nsdServiceInfo: NsdServiceInfo) {
                Log.d("NSD", "Service registered: ${nsdServiceInfo.serviceName}")
                registeredServiceName = nsdServiceInfo.serviceName
            }

            override fun onRegistrationFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
                Log.e("NSD", "Service registration failed: $errorCode")
            }

            override fun onServiceUnregistered(arg0: NsdServiceInfo) {}
            override fun onUnregistrationFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {}
        }
        try {
            nsdManager.registerService(serviceInfo, NsdManager.PROTOCOL_DNS_SD, registrationListener)
        } catch (e: Exception) {
            Log.e("NSD", "registerService failed: ${e.message}")
            registrationListener = null
        }
    }

    fun discoverServices() {
        val listener = object : NsdManager.DiscoveryListener {
            // stopServiceDiscovery() on a listener that never started throws on the
            // NSD thread, so a failed start just forgets the listener.
            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.e("NSD", "Discovery start failed: $errorCode")
                if (discoveryListener === this) discoveryListener = null
            }

            override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.e("NSD", "Discovery stop failed: $errorCode")
            }

            override fun onDiscoveryStarted(serviceType: String) {
                Log.d("NSD", "Discovery started")
            }

            override fun onDiscoveryStopped(serviceType: String) {
                Log.d("NSD", "Discovery stopped")
            }

            override fun onServiceFound(serviceInfo: NsdServiceInfo) {
                if (discoveryListener !== this) return
                if (serviceInfo.serviceType == serviceType && serviceInfo.serviceName != registeredServiceName) {
                    synchronized(resolveQueue) { resolveQueue.addLast(serviceInfo) }
                    resolveNext()
                }
            }

            override fun onServiceLost(serviceInfo: NsdServiceInfo) {
                if (discoveryListener !== this) return
                Log.d("NSD", "Service lost: ${serviceInfo.serviceName}")
                this@NsdHelper.listener.onDeviceRemoved(serviceInfo.serviceName)
            }
        }
        discoveryListener = listener
        try {
            nsdManager.discoverServices(serviceType, NsdManager.PROTOCOL_DNS_SD, listener)
        } catch (e: Exception) {
            Log.e("NSD", "discoverServices failed: ${e.message}")
            discoveryListener = null
        }
    }

    fun stopDiscovery() {
        val listener = discoveryListener ?: return
        discoveryListener = null
        synchronized(resolveQueue) { resolveQueue.clear() }
        try {
            nsdManager.stopServiceDiscovery(listener)
        } catch (e: Exception) {
            Log.d("NSD", "stop: ${e.message}")
        }
    }

    @Suppress("DEPRECATION")
    private fun resolveNext() {
        val serviceInfo = synchronized(resolveQueue) {
            // A resolve can get lost with the network: don't wait for it forever.
            if (resolvingSince != 0L && SystemClock.elapsedRealtime() - resolvingSince < RESOLVE_TIMEOUT_MS) return
            val next = resolveQueue.removeFirstOrNull()
            resolvingSince = if (next != null) SystemClock.elapsedRealtime() else 0L
            next ?: return
        }
        val resolveListener = object : NsdManager.ResolveListener {
            override fun onResolveFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
                Log.e("NSD", "Resolve failed: $errorCode")
                resolveDone()
            }

            override fun onServiceResolved(resolved: NsdServiceInfo) {
                val host: InetAddress? = resolved.host
                if (host != null) {
                    val role = resolved.attributes["role"]?.let { String(it, Charsets.UTF_8) }
                    val isMac = role?.equals("mac", ignoreCase = true)
                        ?: resolved.serviceName.contains("Mac", ignoreCase = true)
                    Log.d("NSD", "Resolved ${resolved.serviceName} at $host:${resolved.port} (${if (isMac) "Mac" else "phone"})")
                    listener.onDeviceDiscovered(resolved.serviceName, host, resolved.port, isMac)
                }
                resolveDone()
            }
        }
        try {
            nsdManager.resolveService(serviceInfo, resolveListener)
        } catch (e: Exception) {
            Log.e("NSD", "Resolve exception: ${e.message}")
            resolveDone()
        }
    }

    private fun resolveDone() {
        synchronized(resolveQueue) { resolvingSince = 0L }
        resolveNext()
    }

    fun stop() {
        try {
            registrationListener?.let { nsdManager.unregisterService(it) }
        } catch (e: Exception) {
            Log.e("NSD", "Unregister failed: ${e.message}")
        }
        registrationListener = null
        stopDiscovery()
    }

    private companion object {
        const val RESOLVE_TIMEOUT_MS = 10_000L
    }
}
