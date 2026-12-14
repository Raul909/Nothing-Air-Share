package com.nothing.airshare

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.util.Log
import java.net.InetAddress
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.atomic.AtomicBoolean

class NsdHelper(context: Context, private val listener: NsdListener) {
    private val nsdManager = context.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val serviceType = "_nothing-share._tcp."
    private var registrationListener: NsdManager.RegistrationListener? = null
    private var discoveryListener: NsdManager.DiscoveryListener? = null
    private var registeredServiceName: String = "Nothing Phone Share"

    private val resolveQueue = LinkedBlockingQueue<NsdServiceInfo>()
    private val isResolving = AtomicBoolean(false)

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
                if (serviceInfo.serviceType == serviceType && serviceInfo.serviceName != registeredServiceName) {
                    resolveQueue.add(serviceInfo)
                    resolveNext()
                }
            }

            override fun onServiceLost(serviceInfo: NsdServiceInfo) {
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

    /**
     * Wi-Fi came back: start discovery again. A start that failed earlier (Wi-Fi
     * off at boot) used to leave the phone unable to find the Mac for good.
     */
    fun restartDiscovery() {
        discoveryListener?.let {
            try { nsdManager.stopServiceDiscovery(it) } catch (e: Exception) { Log.d("NSD", "stop: ${e.message}") }
        }
        discoveryListener = null
        resolveQueue.clear()
        isResolving.set(false)
        discoverServices()
    }

    @Suppress("DEPRECATION")
    private fun resolveNext() {
        if (!isResolving.compareAndSet(false, true)) return
        val serviceInfo = resolveQueue.poll()
        if (serviceInfo == null) {
            isResolving.set(false)
            return
        }
        val resolveListener = object : NsdManager.ResolveListener {
            override fun onResolveFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
                Log.e("NSD", "Resolve failed: $errorCode")
                isResolving.set(false)
                resolveNext()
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
                isResolving.set(false)
                resolveNext()
            }
        }
        try {
            nsdManager.resolveService(serviceInfo, resolveListener)
        } catch (e: Exception) {
            Log.e("NSD", "Resolve exception: ${e.message}")
            isResolving.set(false)
            resolveNext()
        }
    }

    fun stop() {
        try {
            registrationListener?.let { nsdManager.unregisterService(it) }
        } catch (e: Exception) {
            Log.e("NSD", "Unregister failed: ${e.message}")
        }
        try {
            discoveryListener?.let { nsdManager.stopServiceDiscovery(it) }
        } catch (e: Exception) {
            Log.e("NSD", "Stop discovery failed: ${e.message}")
        }
        registrationListener = null
        discoveryListener = null
        resolveQueue.clear()
    }
}
