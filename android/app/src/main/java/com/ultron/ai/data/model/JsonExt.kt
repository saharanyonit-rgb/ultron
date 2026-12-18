package com.ultron.ai.data.model

import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonPrimitive

// ── JSON helpers (tolerant parsing of backend payloads) ──────────────

/** If the element is an array, returns it; otherwise null. */
fun JsonElement?.jsonArrayOrNull(): JsonArray? =
    this?.takeIf { it.isJsonArray }?.asJsonArray

/** Best-effort extraction of human-readable text from a backend payload. */
fun JsonElement?.extractText(): String? {
    if (this == null) return null
    when {
        this is JsonPrimitive && asString.isNotBlank() -> return asString
        this is JsonObject -> {
            val keys = listOf(
                "response", "message", "text", "reply", "output",
                "answer", "content", "result", "summary"
            )
            for (k in keys) {
                val v = asJsonObject.stringOrNull(k)
                if (!v.isNullOrBlank()) return v
            }
            asJsonObject.jsonObjectOrNull("response")?.stringOrNull("text")
                ?.takeIf { it.isNotBlank() }
                ?.let { return it }
            asJsonObject.jsonObjectOrNull("message")?.stringOrNull("content")
                ?.takeIf { it.isNotBlank() }
                ?.let { return it }
        }
        this.isJsonArray && asJsonArray.size() > 0 ->
            asJsonArray[0].extractText()?.let { return it }
    }
    return null
}

fun JsonObject.stringOrNull(key: String): String? =
    if (has(key) && !get(key).isJsonNull) get(key).asString else null

fun JsonObject.safe(key: String, def: String): String = stringOrNull(key) ?: def

fun JsonObject.booleanOr(key: String, def: Boolean): Boolean =
    if (has(key) && get(key).isJsonPrimitive) get(key).asBoolean else def

fun JsonObject.intOr(key: String, def: Int): Int =
    if (has(key) && get(key).isJsonPrimitive) {
        try { get(key).asInt } catch (e: NumberFormatException) { def }
    } else def

fun JsonObject.longOrNull(key: String): Long? =
    if (has(key) && get(key).isJsonPrimitive && !get(key).isJsonNull) {
        try { get(key).asLong } catch (e: NumberFormatException) { null }
    } else null

fun JsonObject.jsonObjectOrNull(key: String): JsonObject? =
    if (has(key) && get(key).isJsonObject) get(key).asJsonObject else null

fun JsonObject.jsonArrayOrNull(key: String): JsonArray? =
    if (has(key) && get(key).isJsonArray) get(key).asJsonArray else null