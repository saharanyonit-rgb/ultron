package com.ultron.ai.data.local

import android.content.Context
import android.util.Log
import com.google.gson.Gson
import com.google.gson.reflect.TypeToken
import com.ultron.ai.data.model.EntryStatus
import com.ultron.ai.data.model.HistoryEntry
import com.ultron.ai.data.model.HistoryKind
import java.io.File
import java.util.UUID
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

/**
 * Module 10 — Activity / task history.
 *
 * Keeps a bounded, ordered list of everything the user asked and what JARVIS
 * did, persisted to disk so it survives restarts. The UI exposes it via
 * [entries] and this repository also offers typed helpers to append the
 * various activity kinds.
 */
class HistoryRepository(context: Context) {

    private val appContext = context.applicationContext
    private val file = File(appContext.filesDir, "jarvis_history.json")
    private val gson = Gson()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val listType = object : TypeToken<List<HistoryEntry>>() {}.type

    private val _entries = MutableStateFlow<List<HistoryEntry>>(emptyList())
    val entries: StateFlow<List<HistoryEntry>> = _entries

    var limit: Int = DEFAULT_LIMIT

    init {
        scope.launch {
            val loaded = loadFromDisk()
            _entries.value = loaded
        }
    }

    fun addCommand(text: String, sessionId: String = "") =
        append(HistoryEntry(newId(), now(), HistoryKind.COMMAND, text, sessionId = sessionId))

    fun addVoice(text: String, sessionId: String = "") =
        append(HistoryEntry(newId(), now(), HistoryKind.VOICE, text, sessionId = sessionId))

    fun addResponse(text: String, sessionId: String = "") =
        append(HistoryEntry(newId(), now(), HistoryKind.RESPONSE, text, sessionId = sessionId))

    fun addResult(text: String, detail: String = "", status: EntryStatus = EntryStatus.DONE, sessionId: String = "") =
        append(HistoryEntry(newId(), now(), HistoryKind.RESULT, text, detail, status, sessionId))

    fun addSystem(text: String, detail: String = "") =
        append(HistoryEntry(newId(), now(), HistoryKind.SYSTEM, text, detail))

    fun clear() {
        _entries.value = emptyList()
        scope.launch { persist() }
    }

    private fun append(entry: HistoryEntry) {
        _entries.value = (_entries.value + entry).takeLast(limit)
        scope.launch { persist() }
    }

    @Synchronized
    private fun persist() {
        try {
            file.parentFile?.mkdirs()
            file.writeText(gson.toJson(_entries.value))
        } catch (e: Exception) {
            Log.w(TAG, "Failed to persist history", e)
        }
    }

    private fun loadFromDisk(): List<HistoryEntry> {
        return try {
            if (!file.exists()) emptyList()
            else gson.fromJson<List<HistoryEntry>>(file.readText(), listType).orEmpty()
        } catch (e: Exception) {
            Log.w(TAG, "Failed to load history", e)
            emptyList()
        }
    }

    private fun newId(): String = UUID.randomUUID().toString()
    private fun now(): Long = System.currentTimeMillis()

    companion object {
        private const val TAG = "HistoryRepository"
        private const val DEFAULT_LIMIT = 500
    }
}