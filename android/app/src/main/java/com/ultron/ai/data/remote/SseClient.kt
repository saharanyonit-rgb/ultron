package com.ultron.ai.data.remote

import com.google.gson.Gson
import com.google.gson.JsonObject
import com.ultron.ai.data.model.JarvisEvent
import java.io.IOException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import okhttp3.Call
import okhttp3.Callback
import okhttp3.Response

/**
 * Module 4 — WebSocket client (backed by SSE to match the JARVIS backend).
 *
 * Fires off a long-lived GET to /api/events and translates the
 * Server-Sent-Events stream (event:/data: frames) into a [JarvisEvent] flow.
 * Any disconnect — whether the server closes the stream or the network drops —
 * is reported through [onClosed] so the connection-recovery module can react.
 */
class SseClient(private val http: JarvisHttpClient) {

    private val gson = Gson()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private val _events = MutableSharedFlow<JarvisEvent>(extraBufferCapacity = 256)
    val events: SharedFlow<JarvisEvent> = _events.asSharedFlow()

    @Volatile
    private var call: Call? = null

    /** Invoked when the event stream closes (always from a background thread). */
    @Volatile
    var onClosed: (() -> Unit)? = null

    /** Invoked on transient transport errors before [onClosed]. */
    @Volatile
    var onError: ((String) -> Unit)? = null

    fun start() {
        stop()
        val current = http.rawClient().newCall(http.newSseRequest())
        call = current
        current.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                if (call.isCanceled()) return
                _events.tryEmit(JarvisEvent("sse_error", null))
                onError?.invoke(e.message ?: "SSE connection failure")
                onClosed?.invoke()
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    if (!it.isSuccessful) {
                        _events.tryEmit(JarvisEvent("sse_http_error", null))
                        onError?.invoke("SSE HTTP ${it.code}")
                    } else {
                        val source = it.body?.source() ?: run {
                            onClosed?.invoke()
                            return
                        }
                        var eventName = "message"
                        val dataLines = StringBuilder()
                        while (true) {
                            val line = source.readUtf8Line() ?: break
                            when {
                                line.isBlank() -> {
                                    dispatch(eventName, dataLines.toString())
                                    eventName = "message"
                                    dataLines.setLength(0)
                                }
                                line.startsWith(":") -> Unit // SSE comment
                                line.startsWith("event:") ->
                                    eventName = line.substringAfter(':').trim()
                                line.startsWith("data:") -> {
                                    if (dataLines.isNotEmpty()) dataLines.append('\n')
                                    dataLines.append(line.substringAfter(':').trimStart())
                                }
                            }
                        }
                    }
                    // Stream ended (EOF or error frame): always signal the recovery layer.
                    if (!call.isCanceled()) onClosed?.invoke()
                }
            }
        })
    }

    fun stop() {
        call?.cancel()
        call = null
    }

    private fun dispatch(eventName: String, data: String) {
        val json: JsonObject? = if (data.isBlank()) {
            null
        } else {
            runCatching { gson.fromJson(data, JsonObject::class.java) }
                .getOrElse { JsonObject().apply { addProperty("raw", data.take(256)) } }
        }
        _events.tryEmit(JarvisEvent(eventName, json))
    }
}