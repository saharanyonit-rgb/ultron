package com.ultron.ai.data.remote

import android.util.Log
import com.google.gson.JsonObject
import com.ultron.ai.data.model.JarvisStatus
import com.ultron.ai.data.model.PermissionInfo
import com.ultron.ai.data.model.ToolInfo
import com.ultron.ai.data.model.extractText
import com.ultron.ai.data.model.jsonArrayOrNull
import com.ultron.ai.data.model.jsonObjectOrNull
import com.ultron.ai.data.model.safe

/**
 * Module 2 (API half) — typed calls against the JARVIS backend
 * (mirrors frontend/js/api.js endpoints).
 */
class JarvisApi(private val http: JarvisHttpClient) {

    /** GET /api/status — heartbeat + identity. */
    suspend fun status(): JarvisStatus? =
        tryGet("/api/status")?.let { JarvisStatus.fromJson(it as? JsonObject) }

    /**
     * One-shot reachability probe used by Settings ("Test connection")
     * without disturbing the live connection.
     */
    suspend fun probeStatus(config: com.ultron.ai.data.model.ServerConfig): JarvisStatus? =
        http.probeStatus(config)?.let { JarvisStatus.fromJson(it) }

    /**
     * Like [status] but lets [JarvisApiException] (e.g. 401 bad token) and
     * network failures propagate so the caller can tell "unreachable" from
     * "rejected".
     */
    suspend fun statusStrict(): JarvisStatus? =
        http.getJson("/api/status")?.let { JarvisStatus.fromJson(it as? JsonObject) }

    /** GET /api/system/info */
    suspend fun systemInfo(): JsonObject? = tryGet("/api/system/info") as? JsonObject

    /** GET /api/orchestrator — current goal/task state. */
    suspend fun orchestrator(): JsonObject? = tryGet("/api/orchestrator") as? JsonObject

    /** GET /api/system/metrics */
    suspend fun metrics(): JsonObject? = tryGet("/api/system/metrics") as? JsonObject

    /** GET /api/tools — capabilities the backend exposes. */
    suspend fun tools(): List<ToolInfo> {
        val el = tryGet("/api/tools") ?: return emptyList()
        val result = ArrayList<ToolInfo>()
        val direct = el.jsonArrayOrNull()
        if (direct != null) {
            result += ToolInfo.fromJsonArray(direct)
            return result
        }
        val obj = el as? JsonObject ?: return result
        obj.jsonArrayOrNull("tools")?.let { result += ToolInfo.fromJsonArray(it) }
        obj.jsonArrayOrNull("enabled")?.let { result += ToolInfo.fromJsonArray(it) }
        obj.jsonArrayOrNull("disabled")?.let { result += ToolInfo.fromJsonArray(it) }
        obj.jsonArrayOrNull("available")?.let { result += ToolInfo.fromJsonArray(it) }
        obj.jsonArrayOrNull("capabilities")?.let { result += ToolInfo.fromJsonArray(it) }
        return result.distinctBy { it.id }
    }

    /** GET /api/permissions */
    suspend fun permissions(): List<PermissionInfo> {
        val el = tryGet("/api/permissions") ?: return emptyList()
        return PermissionInfo.fromElement(el)
    }

    /** POST /api/permissions/{id}/allow */
    suspend fun allowPermission(id: String): Boolean {
        return runCatching { http.postJson("/api/permissions/$id/allow", JsonObject()) != null }
            .getOrDefault(false)
    }

    /** POST /api/permissions/{id}/deny */
    suspend fun denyPermission(id: String): Boolean {
        return runCatching { http.postJson("/api/permissions/$id/deny", JsonObject()) != null }
            .getOrDefault(false)
    }

    /** Module 7 — POST /api/goals {description, mode: chat} → natural-language command. */
    suspend fun sendMessage(description: String): String? {
        val body = JsonObject().apply {
            addProperty("description", description)
            addProperty("mode", "chat")
        }
        return runCatching { http.postJson("/api/goals", body)?.extractText() }.getOrNull()
    }

    /** POST /api/execute {command, timeout} — raw command execution. */
    suspend fun executeCommand(command: String, timeoutMs: Long? = null): String? {
        val body = JsonObject().apply {
            addProperty("command", command)
            timeoutMs?.let { addProperty("timeout", it) }
        }
        return runCatching { http.postJson("/api/execute", body)?.extractText() }.getOrNull()
    }

    /** Module 9 (backend path) — POST /api/voice/speak */
    suspend fun speak(text: String): Boolean {
        if (text.isBlank()) return false
        val body = JsonObject().apply { addProperty("text", text) }
        return runCatching { http.postJson("/api/voice/speak", body) != null }.getOrDefault(false)
    }

    /** POST /api/voice/listen — server-side speech recognition fallback. */
    suspend fun listen(timeoutMs: Int? = null): String? {
        val body = JsonObject().apply { timeoutMs?.let { addProperty("timeout", it) } }
        return runCatching { http.postJson("/api/voice/listen", body)?.extractText() }.getOrNull()
    }

    /** Realtime stream request (module 4) — consumed by SseClient. */
    fun eventsRequest() = http.newSseRequest()

    private suspend fun tryGet(path: String) =
        runCatching { http.getJson(path) }.onFailure { Log.w(TAG, "GET $path failed: ${it.message}") }.getOrNull()

    companion object {
        private const val TAG = "JarvisApi"
    }
}