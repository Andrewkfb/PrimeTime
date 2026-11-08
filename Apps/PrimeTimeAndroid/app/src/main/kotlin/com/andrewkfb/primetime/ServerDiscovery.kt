package com.andrewkfb.primetime

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Handler
import android.os.Looper
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/** Resolutions are serialized for older Fire TV NSD implementations. Callbacks never outlive setup. */
class ServerDiscovery(context: Context) {
    data class Server(val name: String, val address: String)
    var servers by mutableStateOf<List<Server>>(emptyList()); private set
    var message by mutableStateOf("Looking for nearby servers. Manual LAN or Tailscale addresses also work."); private set
    private val manager = context.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val wifi = context.getSystemService(Context.WIFI_SERVICE) as? WifiManager
    private val main = Handler(Looper.getMainLooper())
    private var multicast: WifiManager.MulticastLock? = null
    private var listener: NsdManager.DiscoveryListener? = null
    private var generation = 0
    private val present = mutableSetOf<String>()
    private val pending = ArrayDeque<NsdServiceInfo>()
    private var resolving = false
    private val found = mutableMapOf<String, Server>()

    fun start() {
        stop(); val run = generation
        fun dispatch(action: () -> Unit) { main.post { if (generation == run) action() } }
        val observer = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(type: String) {}
            override fun onDiscoveryStopped(type: String) {}
            override fun onStartDiscoveryFailed(type: String, code: Int) = dispatch {
                message = "Discovery unavailable. Enter the server address manually."; stop()
            }
            override fun onStopDiscoveryFailed(type: String, code: Int) {}
            override fun onServiceFound(info: NsdServiceInfo) = dispatch {
                if (present.add(info.serviceName)) { pending.add(info); resolveNext(run) }
            }
            override fun onServiceLost(info: NsdServiceInfo) = dispatch {
                present.remove(info.serviceName); found.remove(info.serviceName); refresh()
            }
        }
        listener = observer
        try {
            multicast = wifi?.createMulticastLock("primetime-discovery")?.apply { setReferenceCounted(false); acquire() }
            manager.discoverServices("_primetime._tcp.", NsdManager.PROTOCOL_DNS_SD, observer)
        } catch (_: Exception) { message = "Discovery unavailable. Enter the server address manually."; stop() }
    }
    @Suppress("DEPRECATION")
    private fun resolveNext(run: Int) {
        if (resolving || pending.isEmpty() || run != generation) return
        val info = pending.removeFirst(); resolving = true
        fun finish(resolved: NsdServiceInfo?) { main.post {
            if (run != generation) return@post
            resolving = false
            if (resolved != null && present.contains(info.serviceName) && resolved.port in 1..65535) {
                resolved.host?.hostAddress?.let { host ->
                    val authority = if (host.contains(':')) "[${host.replace("%", "%25")}]" else host
                    found[info.serviceName] = Server(info.serviceName, "http://$authority:${resolved.port}"); refresh()
                }
            }
            resolveNext(run)
        } }
        try { manager.resolveService(info, object : NsdManager.ResolveListener {
            override fun onResolveFailed(service: NsdServiceInfo, code: Int) = finish(null)
            override fun onServiceResolved(service: NsdServiceInfo) = finish(service)
        }) } catch (_: Exception) { finish(null) }
    }
    private fun refresh() { servers = found.values.distinctBy { it.address }.sortedBy { it.name } }
    fun stop() {
        generation++
        listener?.let { try { manager.stopServiceDiscovery(it) } catch (_: Exception) {} }; listener = null
        multicast?.let { if (it.isHeld) it.release() }; multicast = null
        present.clear(); pending.clear(); found.clear(); resolving = false; servers = emptyList()
    }
}
