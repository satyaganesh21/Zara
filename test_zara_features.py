import importlib.util
from pathlib import Path

APP_PATH = Path(__file__).resolve().parent / 'zara-assistant' / 'app.py'

spec = importlib.util.spec_from_file_location('zara_app', APP_PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_system_snapshot_reports_live_desktop_metrics():
    snapshot = module.get_system_snapshot()
    assert isinstance(snapshot, dict)
    assert 'cpu_percent' in snapshot
    assert 'memory_percent' in snapshot
    assert 'status_text' in snapshot


def test_project_command_recognizes_file_open_requests():
    action = module.classify_project_command('open text to image generation')
    assert action is not None
    assert action[0] == 'open_file'
    assert 'text to image generation' in action[1].lower()


def test_system_health_phrase_routes_to_status_command():
    action = module.classify_project_command('how is my computer doing')
    assert action == ('status', 'system')


def test_monitor_endpoint_returns_live_metrics():
    response = module.app.test_client().get('/assistant/monitor')
    assert response.status_code == 200
    payload = response.get_json()
    assert payload['status_text']
    assert 0 <= payload['memory_percent'] <= 100
    assert 0 <= payload['disk_percent'] <= 100


def test_monitor_endpoint_allows_tauri_origin():
    response = module.app.test_client().get(
        '/assistant/monitor', headers={'Origin': 'https://tauri.localhost'}
    )
    assert response.headers['Access-Control-Allow-Origin'] == 'https://tauri.localhost'


def test_tauri_asset_bundle_reuses_existing_zara_ui():
    import json

    config_path = Path(__file__).resolve().parent / 'zara-app' / 'src-tauri' / 'tauri.conf.json'
    config = json.loads(config_path.read_text(encoding='utf-8'))
    frontend_path = config_path.parent / config['build']['frontendDist']
    assert frontend_path.resolve() == (Path(__file__).resolve().parent / 'zara-assistant' / 'templates').resolve()
    assert (frontend_path / 'index.html').is_file()


def test_frontend_uses_saved_backend_url_for_api_calls():
    html_path = Path(__file__).resolve().parent / 'zara-assistant' / 'templates' / 'index.html'
    html = html_path.read_text(encoding='utf-8')
    assert "localStorage.getItem(API_BASE_KEY)" in html
    assert "apiFetch('/trigger_zara'" in html
    assert "fetch('/trigger_zara'" not in html


def test_desktop_intents_are_mapped_to_registered_tools():
    assert module.classify_desktop_intent("What's my battery?") == ("battery_status", {})
    assert module.classify_desktop_intent("Set volume to 40%") == (
        "volume_control", {"operation": "set", "percentage": 40}
    )
    assert module.classify_desktop_intent("Open VS Code") == (
        "launch_application", {"application": "vscode"}
    )
    assert module.classify_desktop_intent("Run this arbitrary command") is None


def test_trigger_route_passes_successful_tool_result_to_reasoning(monkeypatch):
    tool_result = {
        "success": True,
        "tool": "battery_status",
        "data": {"available": True, "percent": 43, "charging": False},
        "error": None,
    }
    observed = {}
    monkeypatch.setattr(module, "dispatch_tool", lambda name, args: tool_result)

    def fake_ai_reply(user_text, lang_code, tool_result=None):
        observed["tool_result"] = tool_result
        return "You have 43% battery remaining."

    monkeypatch.setattr(module, "generate_ai_reply", fake_ai_reply)
    response = module.app.test_client().post(
        "/trigger_zara", json={"text": "What's my battery?", "lang": "en-IN"}
    )

    assert response.status_code == 200
    assert response.get_json()["tool_result"] == tool_result
    assert observed["tool_result"] == tool_result


def test_trigger_route_does_not_claim_failed_tool_succeeded(monkeypatch):
    tool_result = {
        "success": False,
        "tool": "launch_application",
        "data": None,
        "error": "VS Code was not found on this computer.",
    }
    monkeypatch.setattr(module, "dispatch_tool", lambda name, args: tool_result)
    monkeypatch.setattr(
        module,
        "generate_ai_reply",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("model must not override tool failure")),
    )
    response = module.app.test_client().post(
        "/trigger_zara", json={"text": "Open VS Code", "lang": "en-IN"}
    )

    assert response.status_code == 200
    assert "couldn't complete" in response.get_json()["reply"]
    assert "not found" in response.get_json()["reply"]


def test_proactive_monitor_debounces_battery_and_cpu_alerts():
    from types import SimpleNamespace
    import proactive_monitor

    state = proactive_monitor.HealthMonitorState()
    low_battery = SimpleNamespace(percent=15, power_plugged=False)
    charging = SimpleNamespace(percent=15, power_plugged=True)

    assert [kind for kind, _ in state.update(low_battery, 10)] == ["battery"]
    assert state.update(low_battery, 10) == []
    assert state.update(charging, 10) == []
    assert [kind for kind, _ in state.update(low_battery, 10)] == ["battery"]

    for _ in range(proactive_monitor.CPU_PERSISTENCE_CHECKS - 1):
        assert not any(kind == "cpu" for kind, _ in state.update(charging, 95))
    assert [kind for kind, _ in state.update(charging, 95)] == ["cpu"]
    assert not any(kind == "cpu" for kind, _ in state.update(charging, 98))
    state.update(charging, 20)
    for _ in range(proactive_monitor.CPU_PERSISTENCE_CHECKS - 1):
        state.update(charging, 95)
    assert [kind for kind, _ in state.update(charging, 95)] == ["cpu"]


def test_notification_endpoint_drains_queued_alerts():
    import proactive_monitor

    proactive_monitor.drain_notifications()
    proactive_monitor._notify("battery", "Battery is low.")
    response = module.app.test_client().get("/assistant/notifications")

    assert response.status_code == 200
    assert [item["message"] for item in response.get_json()["notifications"]] == ["Battery is low."]
    assert module.app.test_client().get("/assistant/notifications").get_json()["notifications"] == []


def test_application_launcher_uses_only_allowlisted_executable(monkeypatch):
    import desktop_tools

    started = []
    monkeypatch.setattr(
        desktop_tools, "_application_registry", lambda: {"vscode": [r"C:\Apps\Code.exe"]}
    )
    monkeypatch.setattr(desktop_tools.os.path, "isfile", lambda path: True)
    monkeypatch.setattr(
        desktop_tools.subprocess,
        "Popen",
        lambda command, **kwargs: started.append((command, kwargs)),
    )

    result = desktop_tools.dispatch_tool("launch_application", {"application": "vscode"})
    rejected = desktop_tools.dispatch_tool("launch_application", {"application": "powershell"})

    assert result["success"] is True
    assert started == [([r"C:\Apps\Code.exe"], {"shell": False, "close_fds": True})]
    assert rejected["success"] is False


def test_screenshot_tool_saves_a_file_without_visual_claims(monkeypatch, tmp_path):
    import desktop_tools
    import sys
    from types import SimpleNamespace

    class FakeScreenshot:
        def save(self, path):
            Path(path).write_bytes(b"fake image")

    monkeypatch.setattr(desktop_tools, "SCREENSHOT_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "pyautogui", SimpleNamespace(screenshot=FakeScreenshot))

    result = desktop_tools.dispatch_tool("screenshot")

    assert result["success"] is True
    assert Path(result["data"]["path"]).is_file()
    assert result["data"]["visual_analysis_available"] is False


def test_volume_tool_rejects_out_of_range_values_without_touching_audio(monkeypatch):
    import desktop_tools

    result = desktop_tools.dispatch_tool(
        "volume_control", {"operation": "set", "percentage": 101}
    )

    assert result["success"] is False
    assert "between 0 and 100" in result["error"]


def test_speak_endpoint_uses_configured_voice_and_cleans_temp_file(monkeypatch):
    captured = {}

    async def fake_save(text, voice, path):
        captured["voice"] = voice
        captured["path"] = path
        Path(path).write_bytes(b"fake mp3")

    monkeypatch.setattr(module, "save_neural_voice", fake_save)
    response = module.app.test_client().post(
        "/speak", json={"text": "Hello", "lang": "en-IN"}
    )

    assert response.status_code == 200
    assert response.mimetype == "audio/mpeg"
    assert captured["voice"] == "en-IN-NeerjaNeural"
    response.close()
    assert not Path(captured["path"]).exists()


def test_proactive_alerts_emit_structured_payloads():
    import proactive_monitor

    event = proactive_monitor.emit_proactive_alert(
        "battery_warning",
        "Battery is below 20%. Please connect your charger.",
        {"battery_percent": 18, "charging": False},
        severity="warning",
    )

    assert event["type"] == "battery_warning"
    assert event["severity"] == "warning"
    assert event["message"] == "Battery is below 20%. Please connect your charger."
    assert event["data"]["battery_percent"] == 18
    assert "timestamp" in event


def test_assistant_events_endpoint_streams_alerts():
    response = module.app.test_client().get('/assistant/events')

    assert response.status_code == 200
    assert response.mimetype.startswith('text/event-stream')
    assert 'event:' in response.get_data(as_text=True).lower()


def test_tts_worker_is_initialized_for_isolated_audio():
    assert hasattr(module, '_tts_queue')
    assert hasattr(module, '_tts_worker_thread')
    assert hasattr(module, '_tts_playback_lock')
