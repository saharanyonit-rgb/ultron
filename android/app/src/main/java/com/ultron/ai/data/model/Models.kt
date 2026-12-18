package com.ultron.ai.data.model

import com.google.gson.JsonArray
import com.google.gson.JsonObject

/** How the app locates the JARVIS backend. */
enum class ServerMode(val displayName: String) {
    LOOPBACK("On-device (localhost)"),
    REMOTE("Remote server")
}

/** Backend location. Written through Settings; read by the connection layer. */
data class ServerConfig(
    val mode: ServerMode = ServerMode.LOOPBACK,
    val address: String = "127.0.0.1",
    val port: Int = 8080,
    val useHttps: Boolean = false
) {
    val baseUrl: String
        get() = "${scheme}://$address:$port"

    val scheme: String
        get() = if (useHttps) "https" else "http"

    fun displayUrl(): String = "$scheme://$address:$port"
}

/** Credentials sent to the backend on every request. */
data class AuthInfo(
    val apiKey: String? = null,
    val token: String? = null
) {
    val isConfigured: Boolean
        get() = !apiKey.isNullOrBlank() || !token.isNullOrBlank()
}

/** Response of GET /api/status. */
data class JarvisStatus(
    val status: String,
    val serverType: String?,
    val version: String?,
    val device: String?
) {
    val isOnline: Boolean
        get() = when (status.lowercase()) {
            "running", "online", "ready", "healthy" -> true
            else -> false
        }

    companion object {
        fun fromJson(o: JsonObject?): JarvisStatus? {
            o ?: return null
            return JarvisStatus(
                status = o.safe("status", "unknown"),
                serverType = o.stringOrNull("server"),
                version = o.stringOrNull("version"),
                device = o.stringOrNull("device")
            )
        }
    }
}

/** One pending permission request broadcast via SSE (permission_required). */
data class PendingPermissionRequest(
    val permissionId: String,
    val tool: String,
    val risk: String,
    val reason: String,
    val arguments: Map<String, String> = emptyMap(),
    val createdAt: Long = System.currentTimeMillis()
) {
    companion object {
        fun fromJson(data: JsonObject?): PendingPermissionRequest? {
            data ?: return null
            val id = data.stringOrNull("permission_id") ?: return null
            val toolName = data.stringOrNull("tool") ?: data.stringOrNull("tool_name") ?: "Unknown Tool"
            val riskLevel = data.stringOrNull("risk") ?: data.stringOrNull("risk_level") ?: "medium"
            val reasonText = data.stringOrNull("reason") ?: "Tool requires confirmation"
            val argsMap = mutableMapOf<String, String>()
            data.getAsJsonObject("arguments")?.let { argsObj ->
                for (entry in argsObj.entrySet()) {
                    argsMap[entry.key] = entry.value.toString()
                }
            }
            return PendingPermissionRequest(
                permissionId = id,
                tool = toolName,
                risk = riskLevel,
                reason = reasonText,
                arguments = argsMap
            )
        }
    }
}

/** One capability exposed by the backend (GET /api/tools). */
data class ToolInfo(
    val id: String = "",
    val name: String = "",
    val description: String = "",
    val category: String = "",
    val risk: String = "",
    val enabled: Boolean = true,
    val parameters: String = ""
) {
    companion object {
        fun fromJson(o: JsonObject): ToolInfo {
            val rawId = o.stringOrNull("id") ?: o.stringOrNull("name") ?: ""
            return ToolInfo(
                id = rawId,
                name = o.stringOrNull("name") ?: rawId,
                description = o.stringOrNull("description")
                    ?: o.stringOrNull("summary") ?: "",
                category = o.stringOrNull("category") ?: "",
                risk = o.stringOrNull("risk") ?: o.stringOrNull("risk_level") ?: "",
                enabled = o.booleanOr("enabled", true),
                parameters = o.stringOrNull("parameters") ?: ""
            )
        }

        fun fromJsonArray(arr: JsonArray?): List<ToolInfo> {
            if (arr == null) return emptyList()
            return arr.mapNotNull { if (it.isJsonObject) fromJson(it.asJsonObject) else null }
        }
    }
}

/** One permission gate exposed by the backend (GET /api/permissions). */
data class PermissionInfo(
    val id: String = "",
    val title: String = "",
    val description: String = "",
    val risk: String = "",
    val status: String = ""
) {
    companion object {
        fun fromJson(o: JsonObject): PermissionInfo {
            val id = o.stringOrNull("id") ?: o.stringOrNull("permission_id") ?: ""
            return PermissionInfo(
                id = id,
                title = o.stringOrNull("title") ?: id,
                description = o.stringOrNull("description") ?: "",
                risk = o.stringOrNull("risk") ?: "",
                status = o.stringOrNull("status") ?: ""
            )
        }

        fun fromElement(el: com.google.gson.JsonElement?): List<PermissionInfo> {
            val arr = el?.jsonArrayOrNull()
            if (arr != null) return arr.mapNotNull { p ->
                if (p.isJsonObject) fromJson(p.asJsonObject) else null
            }
            val obj = el as? JsonObject ?: return emptyList()
            return listOfNotNull(obj).map { fromJson(it) }
        }
    }
}

/** Local activity / task history entry (module 10). */
enum class HistoryKind { COMMAND, VOICE, RESPONSE, RESULT, SYSTEM }

enum class EntryStatus { RUNNING, DONE, FAILED, CANCELLED }

data class HistoryEntry(
    val id: String,
    val timestamp: Long,
    val kind: HistoryKind,
    val text: String,
    val detail: String = "",
    val status: EntryStatus = EntryStatus.DONE,
    val sessionId: String = ""
)

/** In-memory chat message for the Command screen. */
enum class ChatRole { USER, ASSISTANT, SYSTEM }

data class ChatMessage(
    val id: String,
    val role: ChatRole,
    val content: String,
    val timestamp: Long = System.currentTimeMillis()
)

/** Visual state of the JARVIS core (orb) on the home screen. */
enum class CoreState { IDLE, CONNECTING, CONNECTED, THINKING, LISTENING, SPEAKING, ERROR, PERMISSION_REQUIRED }

/** One event pushed over the SSE stream (/api/events). */
data class JarvisEvent(
    val type: String,
    val data: JsonObject?
) {
    /**
     * Maps the event to a core visual state transition, or null when the event does
     * not change the core's state.
     */
    fun coreTransition(): CoreState? = when (type) {
        "permission_required" -> CoreState.PERMISSION_REQUIRED
        "goal_created", "planning", "plan_created", "task_started",
        "agent_selected", "step_started", "verifying" -> CoreState.THINKING
        "listening", "recording" -> CoreState.LISTENING
        "speaking", "voice_state" -> {
            when (data?.safe("state", "").orEmpty()) {
                "speaking" -> CoreState.SPEAKING
                "listening" -> CoreState.LISTENING
                else -> null
            }
        }
        "permission_decided", "step_completed", "verified", "completed", "execution_paused",
        "execution_resumed" -> CoreState.CONNECTED
        "error", "failed", "step_failed", "execution_stopped" -> CoreState.ERROR
        else -> null
    }
}