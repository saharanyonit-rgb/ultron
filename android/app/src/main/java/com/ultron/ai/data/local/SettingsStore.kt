package com.ultron.ai.data.local

import android.content.Context
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.ultron.ai.data.model.ServerMode
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

private val Context.settingsDataStore by preferencesDataStore(name = "jarvis_settings")

/** Fully-resolved user settings snapshot used across the app. */
data class AppSettings(
    val serverMode: ServerMode = ServerMode.LOOPBACK,
    val serverAddress: String = "127.0.0.1",
    val serverPort: Int = 8080,
    val serverHttps: Boolean = false,
    val ttsEnabled: Boolean = true,
    val ttsRate: Float = 1.0f,
    val ttsLanguage: String = "en-US",
    val voiceListenTimeoutMs: Int = 5000,
    val historyLimit: Int = 300,
    val keepAlive: Boolean = false,
    val maxRetries: Int = 10,
    val recoveryBaseDelayMs: Int = 1000,
    val enabledTools: Set<String> = emptySet()
) {
    val serverConfig: com.ultron.ai.data.model.ServerConfig
        get() = com.ultron.ai.data.model.ServerConfig(
            mode = serverMode,
            address = serverAddress,
            port = serverPort,
            useHttps = serverHttps
        )
}

/**
 * Module 14 (storage half) — persisted user settings backed by DataStore.
 * Writes reflect into a [StateFlow] so connection and UI code can read a
 * synchronous snapshot.
 */
class SettingsStore(private val context: Context) {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val _settings = MutableStateFlow(AppSettings())

    /** Current settings snapshot (single source of truth for connections). */
    val settings: StateFlow<AppSettings> = _settings

    init {
        scope.launch {
            context.settingsDataStore.data
                .map { it.toSettings() }
                .collectLatest { _settings.value = it }
        }
    }

    suspend fun update(transform: (AppSettings) -> AppSettings) {
        val next = transform(_settings.value)
        context.settingsDataStore.edit { prefs ->
            prefs[MODE] = next.serverMode.name
            prefs[ADDRESS] = next.serverAddress
            prefs[PORT] = next.serverPort
            prefs[HTTPS] = next.serverHttps
            prefs[TTS_ENABLED] = next.ttsEnabled
            prefs[TTS_RATE] = next.ttsRate
            prefs[TTS_LANG] = next.ttsLanguage
            prefs[LOOP_DELAY_TIMEOUT] = next.voiceListenTimeoutMs
            prefs[HISTORY_LIMIT] = next.historyLimit
            prefs[KEEP_ALIVE] = next.keepAlive
            prefs[MAX_RETRIES] = next.maxRetries
            prefs[RECOVERY_BASE_DELAY] = next.recoveryBaseDelayMs
            prefs[ENABLED_TOOLS] = next.enabledTools
        }
    }

    fun loadFromPrefs(prefs: Preferences) {
        _settings.value = prefs.toSettings()
    }

    private fun Preferences.toSettings(): AppSettings {
        val mode = runCatching { ServerMode.valueOf(this[MODE] ?: "") }
            .getOrDefault(ServerMode.LOOPBACK)
        return AppSettings(
            serverMode = mode,
            serverAddress = this[ADDRESS] ?: AppSettings().serverAddress,
            serverPort = this[PORT] ?: AppSettings().serverPort,
            serverHttps = this[HTTPS] ?: AppSettings().serverHttps,
            ttsEnabled = this[TTS_ENABLED] ?: AppSettings().ttsEnabled,
            ttsRate = this[TTS_RATE] ?: AppSettings().ttsRate,
            ttsLanguage = this[TTS_LANG] ?: AppSettings().ttsLanguage,
            voiceListenTimeoutMs = this[LOOP_DELAY_TIMEOUT] ?: AppSettings().voiceListenTimeoutMs,
            historyLimit = this[HISTORY_LIMIT] ?: AppSettings().historyLimit,
            keepAlive = this[KEEP_ALIVE] ?: AppSettings().keepAlive,
            maxRetries = this[MAX_RETRIES] ?: AppSettings().maxRetries,
            recoveryBaseDelayMs = this[RECOVERY_BASE_DELAY] ?: AppSettings().recoveryBaseDelayMs,
            enabledTools = this[ENABLED_TOOLS] ?: AppSettings().enabledTools
        )
    }

    private val MODE = stringPreferencesKey("server_mode")
    private val ADDRESS = stringPreferencesKey("server_address")
    private val PORT = intPreferencesKey("server_port")
    private val HTTPS = booleanPreferencesKey("server_https")
    private val TTS_ENABLED = booleanPreferencesKey("tts_enabled")
    private val TTS_RATE = floatPreferencesKey("tts_rate")
    private val TTS_LANG = stringPreferencesKey("tts_lang")
    private val LOOP_DELAY_TIMEOUT = intPreferencesKey("voice_listen_timeout")
    private val HISTORY_LIMIT = intPreferencesKey("history_limit")
    private val KEEP_ALIVE = booleanPreferencesKey("keep_alive")
    private val MAX_RETRIES = intPreferencesKey("max_retries")
    private val RECOVERY_BASE_DELAY = intPreferencesKey("recovery_base_delay")
    private val ENABLED_TOOLS = stringSetPreferencesKey("enabled_tools")
}