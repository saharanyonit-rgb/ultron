# Tool Verification Matrix

105 tools registered by `ToolRegistry()` (verified by loading). **No tool was executed live** (mutating/destructive tools were out of bounds and no per-tool run was done). "Tested" means only that the tool name appears in `tests/*.py`, not that the test exercises the real operation. No row is therefore marked "fully functional"; the true status of each is UNVERIFIED unless a note says otherwise.

Classification by evidence: Registered = loaded by the registry. Implemented = a `run()` exists. Result = what the audit can honestly claim.

| Tool | Registered | Implemented | Tested | Risk | Module | Result |
|---|---|---|---|---|---|---|
| agenticseek_task | Yes | Yes (run() defined) | No | high | agenticseek_tool | No test references; NOT run |
| browser_press_key | Yes | Yes (run() defined) | No | medium | browser_tools | No test references; NOT run; Falls back to MockBrowser if Playwright missing (B-02) |
| browser_screenshot | Yes | Yes (run() defined) | Unit tests reference name | read | browser_tools | Unit-referenced; live run NOT performed; Falls back to MockBrowser if Playwright missing (B-02) |
| browser_type | Yes | Yes (run() defined) | No | medium | browser_tools | No test references; NOT run; Falls back to MockBrowser if Playwright missing (B-02) |
| cancel_reminder | Yes | Yes (run() defined) | No | low | reminder_tool | No test references; NOT run |
| cancel_scheduled_task | Yes | Yes (run() defined) | No | low | scheduling | No test references; NOT run |
| click_element | Yes | Yes (run() defined) | Unit tests reference name | medium | browser_tools | Unit-referenced; live run NOT performed; Falls back to MockBrowser if Playwright missing (B-02) |
| close_app | Yes | Yes (run() defined) | Unit tests reference name | high | apps | Unit-referenced; live run NOT performed |
| copy_file_full | Yes | Yes (run() defined) | No | medium | file_ops_unrestricted | No test references; NOT run |
| create_automation | Yes | Yes (run() defined) | No | medium | scheduling | No test references; NOT run |
| create_calendar_event | Yes | Yes (run() defined) | No | medium | calendar_tool | No test references; NOT run |
| create_file | Yes | Yes (run() defined) | Unit tests reference name | medium | file_ops | Unit-referenced; live run NOT performed |
| create_note | Yes | Yes (run() defined) | No | low | notes_tool | No test references; NOT run |
| create_reminder | Yes | Yes (run() defined) | No | low | reminder_tool | No test references; NOT run |
| create_table | Yes | Yes (run() defined) | No | medium | database | No test references; NOT run |
| delete_automation | Yes | Yes (run() defined) | No | medium | scheduling | No test references; NOT run |
| delete_file_full | Yes | Yes (run() defined) | Unit tests reference name | high | file_ops_unrestricted | Unit-referenced; live run NOT performed |
| disable_wake_word | Yes | Yes (run() defined) | Unit tests reference name | low | wake_word | Unit-referenced; live run NOT performed |
| download_file | Yes | Yes (run() defined) | No | medium | data_tools | No test references; NOT run |
| empty_recycle_bin | Yes | Yes (run() defined) | Unit tests reference name | high | windows_desktop | Unit-referenced; live run NOT performed |
| enable_wake_word | Yes | Yes (run() defined) | Unit tests reference name | low | wake_word | Unit-referenced; live run NOT performed |
| execute_command | Yes | Yes (run() defined) | Unit tests reference name | critical | execute | Unit-referenced; live run NOT performed; Also exposed unauthenticated at /api/execute (S-01) |
| execute_powershell | Yes | Yes (run() defined) | Unit tests reference name | critical | execute | Unit-referenced; live run NOT performed |
| extract_tables | Yes | Yes (run() defined) | No | read | data_tools | No test references; NOT run |
| fetch_json | Yes | Yes (run() defined) | No | low | web_api | No test references; NOT run |
| fetch_webpage | Yes | Yes (run() defined) | No | read | data_tools | No test references; NOT run |
| fill_form | Yes | Yes (run() defined) | Unit tests reference name | medium | browser_tools | Unit-referenced; live run NOT performed; Falls back to MockBrowser if Playwright missing (B-02) |
| forget | Yes | Yes (run() defined) | Unit tests reference name | medium | memory_tool | Unit-referenced; live run NOT performed |
| generate_ui | Yes | Yes (run() defined) | Unit tests reference name | low | ui_tool | Unit-referenced; live run NOT performed |
| get_active_window | Yes | Yes (run() defined) | Unit tests reference name | read | windows_desktop | Unit-referenced; live run NOT performed |
| get_battery_status | Yes | Yes (run() defined) | Unit tests reference name | read | windows_desktop | Unit-referenced; live run NOT performed |
| get_clipboard | Yes | Yes (run() defined) | Unit tests reference name | read | clipboard | Unit-referenced; live run NOT performed |
| get_current_time | Yes | Yes (run() defined) | No | read | time_tool | No test references; NOT run |
| get_page_links | Yes | Yes (run() defined) | No | read | browser_tools | No test references; NOT run; Falls back to MockBrowser if Playwright missing (B-02) |
| get_screen_info | Yes | Yes (run() defined) | No | read | automation | No test references; NOT run |
| get_system_info | Yes | Yes (run() defined) | Unit tests reference name | read | sysinfo | Unit-referenced; live run NOT performed |
| get_voice_state | Yes | Yes (run() defined) | No | read | voice | No test references; NOT run |
| get_wake_word_state | Yes | Yes (run() defined) | Unit tests reference name | read | wake_word | Unit-referenced; live run NOT performed |
| git_branch | Yes | Yes (run() defined) | No | medium | git_tool | No test references; NOT run |
| git_commit | Yes | Yes (run() defined) | No | high | git_tool | No test references; NOT run |
| git_diff | Yes | Yes (run() defined) | No | read | git_tool | No test references; NOT run |
| git_log | Yes | Yes (run() defined) | No | read | git_tool | No test references; NOT run |
| git_status | Yes | Yes (run() defined) | No | read | git_tool | No test references; NOT run |
| github_clone | Yes | Yes (run() defined) | Unit tests reference name | medium | github_tool | Unit-referenced; live run NOT performed |
| github_create_repo | Yes | Yes (run() defined) | Unit tests reference name | high | github_tool | Unit-referenced; live run NOT performed |
| github_pull | Yes | Yes (run() defined) | Unit tests reference name | medium | github_tool | Unit-referenced; live run NOT performed |
| github_push | Yes | Yes (run() defined) | Unit tests reference name | high | github_tool | Unit-referenced; live run NOT performed |
| github_search | Yes | Yes (run() defined) | Unit tests reference name | read | github_tool | Unit-referenced; live run NOT performed |
| hover_element | Yes | Yes (run() defined) | No | low | browser_tools | No test references; NOT run; Falls back to MockBrowser if Playwright missing (B-02) |
| http_request | Yes | Yes (run() defined) | No | medium | web_api | No test references; NOT run |
| kill_process | Yes | Yes (run() defined) | Unit tests reference name | high | windows_desktop | Unit-referenced; live run NOT performed |
| list_automations | Yes | Yes (run() defined) | No | read | scheduling | No test references; NOT run |
| list_calendar_events | Yes | Yes (run() defined) | No | read | calendar_tool | No test references; NOT run |
| list_directory_full | Yes | Yes (run() defined) | No | read | file_ops_unrestricted | No test references; NOT run |
| list_displays | Yes | Yes (run() defined) | Unit tests reference name | read | windows_desktop | Unit-referenced; live run NOT performed |
| list_memories | Yes | Yes (run() defined) | Unit tests reference name | read | memory_tool | Unit-referenced; live run NOT performed |
| list_notes | Yes | Yes (run() defined) | No | read | notes_tool | No test references; NOT run |
| list_processes | Yes | Yes (run() defined) | Unit tests reference name | read | windows_desktop | Unit-referenced; live run NOT performed |
| list_reminders | Yes | Yes (run() defined) | No | read | reminder_tool | No test references; NOT run |
| list_scheduled_tasks | Yes | Yes (run() defined) | No | read | scheduling | No test references; NOT run |
| list_tables | Yes | Yes (run() defined) | No | read | database | No test references; NOT run |
| list_windows | Yes | Yes (run() defined) | Unit tests reference name | read | windows_desktop | Unit-referenced; live run NOT performed |
| listen | Yes | Yes (run() defined) | Unit tests reference name | medium | voice | Unit-referenced; live run NOT performed |
| lock_workstation | Yes | Yes (run() defined) | Unit tests reference name | medium | windows_desktop | Unit-referenced; live run NOT performed |
| mouse_click | Yes | Yes (run() defined) | Unit tests reference name | medium | automation | Unit-referenced; live run NOT performed |
| mouse_drag | Yes | Yes (run() defined) | No | medium | automation | No test references; NOT run |
| mouse_move | Yes | Yes (run() defined) | Unit tests reference name | medium | automation | Unit-referenced; live run NOT performed |
| mouse_scroll | Yes | Yes (run() defined) | No | low | automation | No test references; NOT run |
| move_file_full | Yes | Yes (run() defined) | No | high | file_ops_unrestricted | No test references; NOT run |
| navigate_url | Yes | Yes (run() defined) | Unit tests reference name | low | browser_tools | Unit-referenced; live run NOT performed; Falls back to MockBrowser if Playwright missing (B-02) |
| open_app | Yes | Yes (run() defined) | Unit tests reference name | low | apps | Unit-referenced; live run NOT performed |
| open_url | Yes | Yes (run() defined) | Unit tests reference name | low | urls | Unit-referenced; live run NOT performed |
| open_windows_tool | Yes | Yes (run() defined) | Unit tests reference name | low | windows_desktop | Unit-referenced; live run NOT performed |
| parse_csv | Yes | Yes (run() defined) | No | read | data_tools | No test references; NOT run |
| parse_html | Yes | Yes (run() defined) | No | read | data_tools | No test references; NOT run |
| parse_json | Yes | Yes (run() defined) | Unit tests reference name | read | data_tools | Unit-referenced; live run NOT performed |
| parse_xml | Yes | Yes (run() defined) | No | read | data_tools | No test references; NOT run |
| play_song | Yes | Yes (run() defined) | Unit tests reference name | medium | browser_tools | Unit-referenced; live run NOT performed; Falls back to MockBrowser if Playwright missing (B-02) |
| press_key | Yes | Yes (run() defined) | No | medium | automation | No test references; NOT run |
| query_database | Yes | Yes (run() defined) | No | medium | database | No test references; NOT run |
| query_json | Yes | Yes (run() defined) | No | read | data_tools | No test references; NOT run |
| read_file | Yes | Yes (run() defined) | Unit tests reference name | read | file_ops | Unit-referenced; live run NOT performed |
| read_file_full | Yes | Yes (run() defined) | No | read | file_ops_unrestricted | No test references; NOT run |
| read_page | Yes | Yes (run() defined) | Unit tests reference name | read | browser_tools | Unit-referenced; live run NOT performed; Falls back to MockBrowser if Playwright missing (B-02) |
| recall | Yes | Yes (run() defined) | Unit tests reference name | read | memory_tool | Unit-referenced; live run NOT performed |
| remember | Yes | Yes (run() defined) | Unit tests reference name | low | memory_tool | Unit-referenced; live run NOT performed |
| run_automation | Yes | Yes (run() defined) | No | high | scheduling | No test references; NOT run |
| schedule_tool | Yes | Yes (run() defined) | No | high | scheduling | No test references; NOT run |
| scroll_page | Yes | Yes (run() defined) | No | low | browser_tools | No test references; NOT run; Falls back to MockBrowser if Playwright missing (B-02) |
| search_files | Yes | Yes (run() defined) | Unit tests reference name | read | file_ops | Unit-referenced; live run NOT performed |
| search_files_full | Yes | Yes (run() defined) | No | read | file_ops_unrestricted | No test references; NOT run |
| search_notes | Yes | Yes (run() defined) | No | read | notes_tool | No test references; NOT run |
| search_ui_design | Yes | Yes (run() defined) | No | read | uiux_pro_max_tool | No test references; NOT run |
| set_clipboard | Yes | Yes (run() defined) | Unit tests reference name | low | clipboard | Unit-referenced; live run NOT performed |
| set_system_volume | Yes | Yes (run() defined) | Unit tests reference name | low | windows_desktop | Unit-referenced; live run NOT performed |
| show_desktop_notification | Yes | Yes (run() defined) | Unit tests reference name | medium | windows_desktop | Unit-referenced; live run NOT performed |
| speak | Yes | Yes (run() defined) | Unit tests reference name | low | voice | Unit-referenced; live run NOT performed |
| summarize_csv | Yes | Yes (run() defined) | No | read | data_tools | No test references; NOT run |
| system_shutdown | Yes | Yes (run() defined) | Unit tests reference name | critical | shutdown | Unit-referenced; live run NOT performed |
| take_screenshot | Yes | Yes (run() defined) | Unit tests reference name | low | screenshot | Unit-referenced; live run NOT performed |
| type_text | Yes | Yes (run() defined) | No | medium | automation | No test references; NOT run |
| vane_search | Yes | Yes (run() defined) | No | low | vane_tool | No test references; NOT run |
| vision_analyze | Yes | Yes (run() defined) | No | medium | vision | No test references; NOT run |
| wait_element | Yes | Yes (run() defined) | No | read | browser_tools | No test references; NOT run; Falls back to MockBrowser if Playwright missing (B-02) |
| write_file_full | Yes | Yes (run() defined) | No | high | file_ops_unrestricted | No test references; NOT run |

Total: 105 tools.
