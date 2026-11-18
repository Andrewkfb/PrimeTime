package com.andrewkfb.primetime.core

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import java.net.HttpURLConnection
import java.net.URI
import java.net.URLEncoder

/** JSON traffic only. Media3 plays the provider URL directly. HTTP redirects are not followed. */
class APIClient(val base: URI, private val transport: suspend (String, URI, String?) -> String = ::httpJSON) {
    companion object {
        fun serverAddress(input: String): URI {
            val text = input.trim().trimEnd('/')
            require(text.isNotEmpty()) { "Enter the server address." }
            val parsed = URI(if ("://" in text) text else "http://$text")
            require(parsed.scheme in listOf("http", "https") && !parsed.host.isNullOrEmpty() && parsed.userInfo == null && parsed.fragment == null) { "Use an HTTP or HTTPS server address." }
            val port = if (parsed.port == -1 && parsed.scheme == "http") 8090 else parsed.port
            require(port == -1 || port in 1..65535) { "Invalid port." }
            return URI(parsed.scheme, null, parsed.host, port, "/", null, null)
        }
    }
    fun url(path: String): String {
        val resolved = base.resolve(path)
        require(resolved.scheme in listOf("http", "https")) { "Unsupported media address." }
        return resolved.toASCIIString()
    }
    private suspend inline fun <reified T> get(path: String): T = wireJSON.decodeFromString(transport("GET", base.resolve(path), null))
    private suspend fun send(method: String, path: String, body: String? = null) = transport(method, base.resolve(path), body)
    suspend fun recordConnection() { runCatching { send("POST", "api/setup/tv-connected") } }
    suspend fun health() = get<Health>("health")
    suspend fun channels() = get<ChannelList>("api/channels")
    suspend fun settings() = get<TVSettings>("api/settings/appletv")
    suspend fun saveSettings(settings: TVSettings): TVSettings = wireJSON.decodeFromString(send("PUT", "api/settings/appletv", wireJSON.encodeToString(settings)))
    suspend fun now(id: Int) = get<Now>("api/now?id=$id")
    suspend fun liveStatus(id: Int) = get<LiveChannelStatus>("api/channels/$id/live")
    suspend fun liveStream(id: Int) = get<Stream>("api/channels/$id/live/stream").url
    suspend fun guide(from: Long, to: Long, offset: Int = 0, limit: Int = 20, number: Int? = null, raw: Boolean = false): Guide {
        val window = if (number == null) "offset=$offset&limit=$limit" else "numbers=$number-$number"
        return get("api/guide?from=${from / 1000}&to=${to / 1000}&$window&raw=${if (raw) 1 else 0}")
    }
    suspend fun favorite(channel: Channel): Channel = wireJSON.decodeFromString(send("PUT", "api/channels/${channel.id}/favorite", wireJSON.encodeToString(Favorite(!channel.favorite))))
    suspend fun watched(itemID: Int) { send("POST", "api/items/$itemID/played") }
    suspend fun problem(airing: Airing, message: String) { send("POST", "api/playback/problems", wireJSON.encodeToString(Problem(airing.itemID, airing.channelID, airing.id, message))) }
    suspend fun home() = get<LibraryHome>("api/ondemand")
    suspend fun detail(item: LibraryItem) = get<Detail>("api/ondemand/${URLEncoder.encode(item.kind, "UTF-8")}/${item.id}")
    suspend fun favorite(item: LibraryItem): LibraryItem {
        val kind = if (item.kind in listOf("videoGroup", "primeCollection")) item.kind else "items"
        return wireJSON.decodeFromString(send("PUT", "api/ondemand/$kind/${item.id}/favorite", wireJSON.encodeToString(Favorite(!item.favorite))))
    }
    suspend fun course(id: Int, numbered: Boolean) { send("PUT", "api/ondemand/groups/$id/course", "{\"numbered\":$numbered}") }
    suspend fun playback(id: Int, event: PlaybackEvent) { send("POST", "api/ondemand/items/$id/playback", wireJSON.encodeToString(event)) }
}

private suspend fun httpJSON(method: String, uri: URI, body: String?): String = withContext(Dispatchers.IO) {
    val connection = uri.toURL().openConnection() as HttpURLConnection
    try {
        connection.requestMethod = method
        connection.instanceFollowRedirects = false
        connection.connectTimeout = 8_000
        connection.readTimeout = if (uri.path.endsWith("/live/stream")) 25_000 else 15_000
        connection.setRequestProperty("Accept", "application/json")
        if (body != null) {
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json")
            connection.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
        }
        val status = connection.responseCode
        check(status in 200..299) { "PrimeTime returned HTTP $status." }
        connection.inputStream.bufferedReader().use { it.readText() }
    } catch (error: java.io.IOException) {
        // IOException messages can include signed URLs. Do not expose them in UI/logs.
        throw IllegalStateException("Can't reach PrimeTime. Check the server and network.")
    } finally { connection.disconnect() }
}
