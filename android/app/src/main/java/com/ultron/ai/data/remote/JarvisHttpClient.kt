package com.ultron.ai.data.remote

import com.ultron.ai.data.model.AuthInfo
import com.ultron.ai.data.model.ServerConfig
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody

/** Base class for every failure surfaced by the HTTP client. */
open class JarvisException(message: String, cause: Throwable? = null) : Exception(message, cause)

/** Transport-level failure (timeout, DNS, socket). */
class JarvisNetworkException(message: String) : JarvisException(message)

/** Non-2xx response from the backend. */
class JarvisApiException(val code: Int, message: String) : JarvisException(message)

/**
 * Module 3 — HTTP API client.
 *
 * Thin OkHttp wrapper with short timeouts, automatic per-request auth headers
 * (API key / bearer token) and JSON helpers. Returns [com.google.gson.JsonElement]
 * so callers can tolerate the backend's loosely-typed payloads.
 */
class JarvisHttpClient(
    private val configProvider: () -> ServerConfig,
    private val authProvider: () -> AuthInfo
) {

    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

    private val client = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .addInterceptor { chain -> chain.proceed(withAuth(chain.request())) }
        .build()

    /**
     * The backend rejects every /api request without its token (HTTP 401), so
     * credentials are attached to all requests, including the Settings probe.
     */
    private fun withAuth(request: Request): Request {
        val info = authProvider()
        val builder = request.newBuilder()
        if (!info.apiKey.isNullOrBlank()) builder.header("X-API-Key", info.apiKey)
        if (!info.token.isNullOrBlank()) builder.header("Authorization", "Bearer ${info.token}")
        return builder.build()
    }

    val baseUrl: String
        get() = configProvider().baseUrl

    fun rawClient(): OkHttpClient = client

    suspend fun getJson(path: String): JsonElement? = request("GET", path, null)

    suspend fun postJson(path: String, body: JsonObject? = null): JsonElement? =
        request("POST", path, body)

    /** SSE request against /api/events; consumed by the realtime client. */
    fun newSseRequest(): Request =
        Request.Builder()
            .url(baseUrl + "/api/events")
            .header("Accept", "text/event-stream")
            .header("Cache-Control", "no-cache")
            .build()

    /**
     * Standalone reachability probe against an arbitrary server config
     * (Settings' "Test connection"). Does not touch the live client.
     */
    suspend fun probeStatus(config: ServerConfig): JsonObject? = withContext(Dispatchers.IO) {
        val probeClient = OkHttpClient.Builder()
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(10, TimeUnit.SECONDS)
            .build()
        val request = withAuth(
            Request.Builder()
                .url(config.baseUrl + "/api/status")
                .get()
                .build()
        )
        try {
            probeClient.newCall(request).execute().use { response ->
                if (response.code == 401 || response.code == 403) {
                    throw JarvisApiException(response.code, "Authentication failed")
                }
                if (!response.isSuccessful) return@use null
                val text = response.body?.string() ?: return@use null
                if (text.isBlank()) null else JsonParserCompat.parse(text) as? JsonObject
            }
        } catch (e: IOException) {
            null
        }
    }

    private suspend fun request(method: String, path: String, body: JsonObject?): JsonElement? =
        withContext(Dispatchers.IO) {
            val requestBuilder = Request.Builder().url(baseUrl + path)
            val request: Request = when (method) {
                "POST" -> requestBuilder.post(jsonBody(body)).build()
                else -> requestBuilder.get().build()
            }
            try {
                client.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) {
                        throw JarvisApiException(
                            response.code,
                            response.body?.string().orEmpty().take(512)
                        )
                    }
                    val text = response.body?.string() ?: return@use null
                    if (text.isBlank()) null
                    else JsonParserCompat.parse(text)
                }
            } catch (e: IOException) {
                throw JarvisNetworkException(e.message ?: "Network error")
            }
        }

    private fun jsonBody(obj: JsonObject?): RequestBody {
        val body = obj ?: JsonObject()
        return body.toString().toRequestBody(jsonMediaType)
    }
}

/** Keeps a single Gson entrypoint for parsing loose backend payloads. */
object JsonParserCompat {
    private val gson = com.google.gson.Gson()
    fun parse(text: String): JsonElement = gson.fromJson(text, JsonElement::class.java)
}