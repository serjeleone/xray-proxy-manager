from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


def test_download_subscription_once_direct_and_proxy(m, manager_factory, monkeypatch):
    instance = manager_factory()
    captured = []
    def run(command, **kwargs):
        captured.append((command, kwargs))
        output_path = Path(command[-1])
        output_path.write_text(json.dumps({"outbounds": [{"protocol": "vless"}]}), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(m.subprocess, "run", run)
    result = instance.download_subscription_once()
    assert len(result) == 1
    assert "--noproxy" in captured[0][0]
    result = instance.download_subscription_once("xray-a")
    assert len(result) == 1
    assert "--socks5-hostname" in captured[1][0]

    instance.proxy_username = "u"
    instance.proxy_password = "p"
    instance.download_subscription_once("xray-a")
    assert "--proxy-user" in captured[2][0]


def test_download_subscription_once_rejects_curl_and_payload_errors(m, manager_factory, monkeypatch):
    instance = manager_factory()
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 1, "", "curl failed"))
    with pytest.raises(RuntimeError, match="curl failed"):
        instance.download_subscription_once()

    def write_payload(payload):
        def run(command, **kwargs):
            Path(command[-1]).write_text(json.dumps(payload), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")
        return run
    monkeypatch.setattr(m.subprocess, "run", write_payload("bad"))
    with pytest.raises(ValueError, match="object or array"):
        instance.download_subscription_once()
    monkeypatch.setattr(m.subprocess, "run", write_payload([1, "x"]))
    with pytest.raises(ValueError, match="no JSON"):
        instance.download_subscription_once()


def test_download_subscription_falls_back_to_running_slots(m, manager_factory):
    instance = manager_factory()
    class Process:
        def poll(self): return None
    instance.slots["xray-a"].process = Process()
    calls = []
    def download(slot=None):
        calls.append(slot)
        if slot is None:
            raise RuntimeError("direct down")
        return [{"slot": slot}]
    instance.download_subscription_once = download
    assert instance.download_subscription() == [{"slot": "xray-a"}]
    assert calls == [None, "xray-a"]
    instance.slots["xray-a"].process = None
    with pytest.raises(RuntimeError, match="direct down"):
        instance.download_subscription()


def test_load_cached_subscription(m, manager_factory, isolated_paths, monkeypatch):
    instance = manager_factory()
    monkeypatch.setattr(m.common, "SUBSCRIPTION_PATH", isolated_paths.SUBSCRIPTION_PATH)
    isolated_paths.SUBSCRIPTION_PATH.write_text(json.dumps({"a": 1}), encoding="utf-8")
    assert instance.load_cached_subscription() == [{"a": 1}]
    isolated_paths.SUBSCRIPTION_PATH.write_text(json.dumps([{"a": 1}, 2]), encoding="utf-8")
    assert instance.load_cached_subscription() == [{"a": 1}]
    isolated_paths.SUBSCRIPTION_PATH.write_text("null", encoding="utf-8")
    assert instance.load_cached_subscription() == []


def test_extract_candidates_filters_direct_and_deduplicates_identical_configs(m, manager_factory):
    instance = manager_factory()
    configs = [{
        "remarks": "🇫🇮 Profile",
        "outbounds": [
            {"tag": "direct", "protocol": "freedom"},
            {"tag": "node", "protocol": "vless", "settings": {"vnext": [{"address": "fi.example", "port": 443}]}},
            {"tag": "node-2", "protocol": "vless", "settings": {"vnext": [{"address": "fi.example", "port": 443}]}},
        ],
    }]
    candidates = instance.extract_candidates(configs)
    assert len(candidates) == 1
    assert candidates[0].name == "🇫🇮 Profile — node"
    assert candidates[0].protocol == "VLESS"
    assert candidates[0].country_code == "FI"
    assert candidates[0].config_revision


def test_candidate_lookup_identity_and_latency(m, manager_factory, candidate_factory):
    first = candidate_factory("first", fingerprint="same", outbound_tag="tag", source_index=0)
    refreshed = candidate_factory("refreshed", fingerprint="same", outbound_tag="tag", source_index=1)
    other = candidate_factory("other", fingerprint="different", outbound_tag="tag", source_index=1)
    instance = manager_factory([first, refreshed, other])
    assert instance.candidate_by_id("first") is first
    assert instance.candidate_by_tag("tag", preferred_source=1) is refreshed
    assert instance.candidate_by_tag("missing") is None
    assert instance.slot_candidate_id("xray-a") == "slot:xray-a"
    assert m.XrayManager.same_outbound(first, refreshed)
    assert not m.XrayManager.same_candidate_identity(first, refreshed)
    assert m.XrayManager.same_candidate_identity(first, first)
    assert not m.XrayManager.same_outbound(first, other)
    assert not m.XrayManager.same_outbound(None, first)
    instance.latencies[first.id] = {"status": "ok", "latency_ms": 42}
    assert instance.candidate_latency_ms(first) == 42
    instance.latencies[first.id] = {"status": "error", "latency_ms": 42}
    assert instance.candidate_latency_ms(first) is None


def test_running_slot_lookup(m, manager_factory, candidate_factory):
    candidate = candidate_factory("running")
    instance = manager_factory([candidate])
    class Process:
        def poll(self): return None
    slot = instance.slots["xray-a"]
    slot.process = Process()
    slot.candidate = candidate
    slot.candidate_id = candidate.id
    assert instance.running_slot_by_candidate_id("slot:xray-a") is slot
    assert instance.running_slot_by_candidate_id(candidate.id) is slot
    assert instance.running_slot_by_candidate_id("missing") is None


def test_choose_initial_candidate_respects_remembered_exclusion_preference_and_delta(
    m, manager_factory, candidate_factory
):
    selected = candidate_factory("selected", country="DE", source_index=0)
    excluded = candidate_factory("excluded", country="RU", source_index=0)
    best = candidate_factory("best", country="NL", source_index=1)
    instance = manager_factory([excluded, selected, best])
    instance.state["active_candidate_id"] = selected.id
    instance.latencies = {
        selected.id: {"status": "ok", "latency_ms": 300},
        best.id: {"status": "ok", "latency_ms": 100},
    }
    instance.auto_switch_preferred_country = "NL"
    assert instance.choose_initial_candidate() is best
    instance.auto_switch_preferred_country = ""
    instance.auto_switch_min_ping_delta_ms = 250
    assert instance.choose_initial_candidate() is selected
    instance.state["active_candidate_id"] = excluded.id
    assert instance.choose_initial_candidate() is best
    instance.candidates = []
    with pytest.raises(RuntimeError, match="No proxy"):
        instance.choose_initial_candidate()


def test_patch_inbounds_for_test_runtime_auth_and_preserve_mode(m, manager_factory):
    instance = manager_factory()
    config = {"inbounds": [{"protocol": "http", "port": 80}, {"protocol": "socks", "port": 1}]}
    test_config = instance.patch_inbounds(config, test_port=19000)
    assert test_config["inbounds"][0]["listen"] == "127.0.0.1"
    assert test_config["inbounds"][0]["settings"]["udp"] is False
    assert test_config["log"]["loglevel"] == "none"

    instance.proxy_username = "user"
    instance.proxy_password = "pass"
    runtime = instance.patch_inbounds(config, slot_tag="xray-a")
    assert runtime["inbounds"] == [runtime["inbounds"][0]]
    assert runtime["inbounds"][0]["listen"] == "0.0.0.0"
    assert runtime["inbounds"][0]["settings"]["auth"] == "password"

    instance.override_inbounds = False
    preserved = instance.patch_inbounds(config, slot_tag="xray-a")
    assert preserved["inbounds"][0]["protocol"] == "http"
    assert preserved["inbounds"][1]["port"] == 10808
    with pytest.raises(ValueError, match="slot_tag"):
        instance.patch_inbounds(config)


def test_build_config_selects_outbound_and_validates_indexes(m, manager_factory):
    instance = manager_factory()
    instance.subscription = [{
        "outbounds": [
            {"tag": "node", "protocol": "vless", "settings": {"vnext": [{"address": "a", "port": 443}]}},
            {"tag": "direct", "protocol": "freedom"},
        ],
        "routing": {"rules": []},
    }]
    candidate = instance.extract_candidates(instance.subscription)[0]
    config = instance.build_config(candidate, slot_tag="xray-a")
    assert config["routing"]["rules"][0]["outboundTag"] == "node"
    assert config["inbounds"][0]["port"] == 10808
    # A saved snapshot survives refreshes; only legacy candidates need indexes.
    instance.subscription = []
    assert instance.build_config(candidate, slot_tag="xray-a") == config
    bad_source = type(candidate)(**{**candidate.__dict__, "source_index": 9, "config": None})
    with pytest.raises(ValueError, match="source config"):
        instance.build_config(bad_source, slot_tag="xray-a")
    bad_outbound = type(candidate)(**{**candidate.__dict__, "outbound_index": 9})
    with pytest.raises(ValueError, match="outbound"):
        instance.build_config(bad_outbound, slot_tag="xray-a")


def test_xray_test_prepare_install_write_and_diff(m, manager_factory, candidate_factory, monkeypatch, tmp_path):
    instance = manager_factory()
    candidate = candidate_factory("c")
    instance.subscription = [candidate_factory("c").__dict__]  # replaced below by build stub
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "Configuration OK", ""))
    ok, output = instance.xray_test(tmp_path / "config.json")
    assert ok and "Configuration OK" in output
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "EOF", ""))
    assert instance.xray_test(tmp_path / "config.json")[0] is False

    instance.build_config = lambda *_args, **_kwargs: {"value": 1}
    instance.xray_test = lambda path: (True, "")
    temp, changed = instance.prepare_slot_config("xray-a", candidate)
    assert changed is True and temp.exists()
    instance.install_prepared_slot_config("xray-a", candidate, temp)
    assert instance.slots["xray-a"].candidate is candidate
    assert instance.runtime_config_differs("xray-a", candidate) is False
    instance.build_config = lambda *_args, **_kwargs: {"value": 2}
    assert instance.runtime_config_differs("xray-a", candidate) is True

    instance.prepare_slot_config = lambda *_args: (tmp_path / "prepared.json", True)
    (tmp_path / "prepared.json").write_text("{}")
    assert instance.write_slot_config("xray-a", candidate) is True


def test_prepare_slot_config_removes_invalid_temp(m, manager_factory, candidate_factory):
    instance = manager_factory()
    candidate = candidate_factory()
    instance.build_config = lambda *a, **k: {"x": 1}
    instance.xray_test = lambda path: (False, "invalid")
    with pytest.raises(RuntimeError, match="invalid"):
        instance.prepare_slot_config("xray-a", candidate)
    assert not instance.slots["xray-a"].config_path.with_name("a.new.json").exists()


def test_validation_logs_normalize_reading_config(m, manager_factory, monkeypatch, tmp_path):
    line = '[Info] infra/conf/serial: Reading config: &{Name:/config/config.xray-b.new.json Format:json}'
    monkeypatch.setattr(m.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(
        [], 23, f'Xray test\n{line}\nFailed to start: invalid config', '',
    ))
    ok, output = manager_factory().xray_test(tmp_path / 'config.json')
    assert not ok
    assert 'Reading config: /config/config.xray-b.new.json' in output
    assert '&{Name:' not in output
    assert 'Failed to start: invalid config' in output


@pytest.mark.parametrize('error', ['', 'download failed; cached subscription retained'])
def test_manual_refresh_logs_actual_outcome(m, manager_factory, isolated_paths, error):
    instance = manager_factory()
    instance.refresh_subscription_sync = lambda **kwargs: instance.state.update(subscription_error=error)
    instance.refresh_subscription_job()
    lines, _ = m.common.ui_log_snapshot(100)
    assert any('manual subscription refresh started' in line for line in lines)
    if error:
        from xpm.errors import human_subscription_error
        assert human_subscription_error(error) in instance.state['jobs']['refresh']['message']
        assert not any('manual subscription refresh completed' in line for line in lines)
    else:
        assert any('manual subscription refresh completed' in line for line in lines)


def test_save_active_clone_and_write_runtime_config(m, manager_factory, candidate_factory, isolated_paths, monkeypatch):
    instance = manager_factory()
    candidate = candidate_factory("active")
    monkeypatch.setattr(m.common, "CONFIG_PATH", isolated_paths.CONFIG_PATH)
    monkeypatch.setattr(m.common, "LAST_GOOD_CONFIG_PATH", isolated_paths.LAST_GOOD_CONFIG_PATH)
    monkeypatch.setattr(m.common, "LAST_GOOD_META_PATH", isolated_paths.LAST_GOOD_META_PATH)
    source = instance.slots["xray-a"]
    source.config_path.write_text(json.dumps({"inbounds": [], "value": 1}), encoding="utf-8")
    source.candidate = candidate
    source.candidate_id = candidate.id
    source.candidate_name = candidate.name
    instance.save_active_config("xray-a", candidate)
    assert isolated_paths.CONFIG_PATH.exists()
    assert json.loads(isolated_paths.LAST_GOOD_META_PATH.read_text())["candidate_id"] == candidate.id

    instance.xray_test = lambda path: (True, "")
    instance.clone_slot_config("xray-a", "xray-b")
    assert instance.slots["xray-b"].candidate is candidate
    assert json.loads(instance.slots["xray-b"].config_path.read_text())["inbounds"][0]["port"] == 10809
    instance.active_slot_tag = "xray-b"
    called = []
    instance.write_slot_config = lambda slot, item: called.append((slot, item.id)) or True
    assert instance.write_runtime_config(candidate) is True
    assert called == [("xray-b", candidate.id)]


def test_save_active_and_clone_missing_config_fail(m, manager_factory, candidate_factory):
    instance = manager_factory()
    candidate = candidate_factory()
    with pytest.raises(RuntimeError, match="missing"):
        instance.save_active_config("xray-a", candidate)
    with pytest.raises(RuntimeError, match="Cannot clone"):
        instance.clone_slot_config("xray-a", "xray-b")



def test_subscription_curl_has_no_retries_and_15_second_limit(m, manager_factory, monkeypatch):
    instance = manager_factory()
    def run(command, **kwargs):
        assert command[command.index("--connect-timeout") + 1] == "15"
        assert command[command.index("--max-time") + 1] == "15"
        assert "--retry" not in command
        assert kwargs["timeout"] == 15
        Path(command[-1]).write_text("{}")
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(m.subprocess, "run", run)
    assert instance.download_subscription_once() == [{}]


@pytest.mark.parametrize(("raw", "expected"), [
    ("curl: (28) Connection timed out after 20002 milliseconds", "Превышен интервал"),
    (subprocess.TimeoutExpired("curl", 15), "Превышен интервал"),
    (TimeoutError("deadline"), "Превышен интервал"),
    ("curl: (6) Could not resolve host", "Не удалось определить"),
    ("curl: (60) certificate problem", "Не удалось проверить сертификат"),
    ("curl: (35) SSL connect error", "Не удалось установить защищённое"),
    ("curl: (67) Authentication failed", "Не удалось пройти авторизацию"),
    ("curl: (7) Failed to connect", "Не удалось подключиться"),
    ("curl: (97) SOCKS5 failed", "Не удалось загрузить подписку через прокси"),
    ("curl: (52) Empty reply", "Сервер подписки не прислал ответ"),
    ("curl: (56) Recv failure", "Соединение с сервером подписки было прервано"),
    ("curl: (3) URL rejected", "Некорректная ссылка"),
    ("curl: (47) Maximum redirects followed", "Сервер подписки перенаправляет"),
    ("Expecting value: line 1 column 1 (char 0)", "Сервер вернул подписку в неподдерживаемом формате"),
    ("curl: (22) The requested URL returned error: 401", "Сервер отклонил доступ"),
    ("curl: (22) The requested URL returned error: 403", "Сервер отклонил доступ"),
    ("curl: (22) The requested URL returned error: 404", "Подписка не найдена"),
    ("curl: (22) The requested URL returned error: 429", "Слишком много запросов"),
    ("curl: (22) The requested URL returned error: 503", "Сервер подписки вернул ошибку"),
    ("offline", "Не удалось обновить подписку"),
    ("Загруженную подписку не удалось применить.", "Загруженную подписку не удалось применить."),
])
def test_human_subscription_errors(raw, expected):
    from xpm.errors import human_subscription_error
    message = human_subscription_error(raw)
    assert message.startswith(expected)
    assert "curl:" not in message
    assert human_subscription_error(message) == message


def test_subscription_status_translates_saved_curl_error(m, manager_factory):
    instance = manager_factory()
    instance.state["subscription_error"] = "curl: (28) Connection timed out after 20002 milliseconds"
    assert instance.status_payload()["subscription"]["error"].startswith("Превышен интервал")
    assert instance.state["subscription_error"].startswith("curl:")


def test_subscription_timeout_still_tries_each_running_slot(m, manager_factory, monkeypatch):
    instance = manager_factory()
    class Process:
        def poll(self): return None
    for slot in instance.slots.values():
        slot.process = Process()
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["timeout"] == 15
        assert command[command.index("--max-time") + 1] == "15"
        raise subprocess.TimeoutExpired(command, 15)
    monkeypatch.setattr(m.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="timed out"):
        instance.download_subscription()
    assert len(calls) == 3
    assert "--socks5-hostname" not in calls[0]
    assert all("--socks5-hostname" in command for command in calls[1:])



def test_subscription_attempt_messages_are_live_numbered_and_reset(m, manager_factory):
    instance = manager_factory()
    class Process:
        def poll(self): return None
    for slot in instance.slots.values():
        slot.process = Process()
    messages_seen = []
    def download(slot=None):
        messages_seen.append(list(instance.status_payload()["subscription"]["attempt_messages"]))
        raise subprocess.TimeoutExpired("curl", 15)
    instance.download_subscription_once = download
    with pytest.raises(RuntimeError):
        instance.download_subscription()
    messages = instance.status_payload()["subscription"]["attempt_messages"]
    assert len(messages) == 3
    assert all(item.startswith("Превышен интервал") for item in messages)
    assert [item[-3:] for item in messages] == ["(1)", "(2)", "(3)"]
    assert messages_seen == [[], messages[:1], messages[:2]]
    lines, _ = m.common.ui_log_snapshot(100)
    assert all(any(message in line for line in lines) for message in messages)
    instance.download_subscription_once = lambda slot=None: [{}]
    instance.download_subscription()
    assert instance.status_payload()["subscription"]["attempt_messages"] == []


def test_successful_subscription_apply_clears_attempt_messages(m, manager_factory, isolated_paths, monkeypatch):
    monkeypatch.setattr(m.common, "SUBSCRIPTION_PATH", isolated_paths.SUBSCRIPTION_PATH)
    instance = manager_factory()
    instance.state["subscription_attempt_messages"] = ["Ошибка соединения. (1)"]
    instance.start_initial_candidate = lambda *args, **kwargs: None
    instance.apply_subscription(
        [{"outbounds": [{"tag": "node", "protocol": "vless",
                         "settings": {"vnext": [{"address": "fi.example", "port": 443}]}}]}],
        True, "",
    )
    assert instance.status_payload()["subscription"]["attempt_messages"] == []
    assert instance.state["subscription_error"] == ""


@pytest.mark.parametrize("dual_slot", [False, True])
def test_startup_retries_remembered_outbound_from_new_subscription(
    m, manager_factory, isolated_paths, dual_slot,
):
    from conftest import DummyProcess
    from xpm.errors import ProbeFailure

    configs = [
        {"remarks": name, "outbounds": [{
            "tag": tag, "protocol": "vless",
            "settings": {"vnext": [{"address": f"{tag}.example", "port": 443}]},
        }]}
        for tag, name in [("italy", "🇮🇹 Italy"), ("brazil", "🇧🇷 Brazil"),
                          ("backup", "🇬🇧 Backup"), ("excluded", "🇷🇺 Excluded")]
    ]
    fresh = configs + [{"remarks": "New", "outbounds": [{
        "tag": "new", "protocol": "vless",
        "settings": {"vnext": [{"address": "new.example", "port": 443}]},
    }]}]
    instance = manager_factory()
    instance.dual_slot_enabled = dual_slot
    instance.selector_control_enabled = False
    instance.active_slot_tag = "xray-b" if dual_slot else "xray-a"
    instance.subscription = configs
    instance.candidates = instance.extract_candidates(configs)
    by_tag = {item.outbound_tag: item for item in instance.candidates}
    instance.active_candidate_id = by_tag["brazil"].id
    instance.state["active_candidate_id"] = by_tag["brazil"].id
    instance.latencies = {
        by_tag[tag].id: {"status": "ok", "latency_ms": latency}
        for tag, latency in [("italy", 330), ("backup", 400), ("excluded", 1)]
    }
    isolated_paths.SUBSCRIPTION_PATH.write_text(json.dumps(configs))
    instance.state["subscription_error"] = "previous error"
    instance.state["subscription_attempt_messages"] = ["previous error (1)"]
    instance.download_subscription = lambda: fresh
    started = []
    processes = []
    saved = []

    def start(tag, candidate):
        slot = instance.slots[tag]
        assert not slot.running()
        started.append(candidate.outbound_tag)
        slot.candidate = candidate
        slot.candidate_id = candidate.id
        slot.candidate_name = candidate.name
        slot.process = DummyProcess()
        processes.append(slot.process)

    def validate(tag, **kwargs):
        if instance.slots[tag].candidate.outbound_tag == "italy":
            raise ProbeFailure("Превышен тайм-аут проверки")
        return 304.0, [(instance.primary_test_url, 304.0)]

    instance.start_slot = start
    instance.validate_slot = validate
    instance.save_active_config = lambda tag, candidate: saved.append(candidate.id)
    instance.initialize()

    assert started == ["italy", "brazil"]
    assert processes[0].terminated
    assert not processes[1].terminated
    assert instance.active_candidate_id == by_tag["brazil"].id
    assert instance.state["last_switch_source"] == "startup_subscription"
    assert instance.latencies[by_tag["italy"].id]["status"] == "error"
    assert instance.latencies[by_tag["brazil"].id]["latency_ms"] == 304
    assert saved == [by_tag["brazil"].id]
    assert instance.switch_history.payload()["total"] == 0
    assert instance.subscription == fresh
    assert json.loads(isolated_paths.SUBSCRIPTION_PATH.read_text()) == fresh
    assert instance.state["subscription_error"] == ""
    assert instance.state["subscription_attempt_messages"] == []
    assert instance.state["subscription_last_success_at"] is not None


@pytest.mark.parametrize("auto_switch", [False, True])
def test_startup_exhaustion_preserves_previous_subscription(
    m, manager_factory, candidate_factory, isolated_paths, auto_switch,
):
    from xpm.errors import ProbeFailure

    old = candidate_factory("old")
    first = candidate_factory("first")
    remembered = candidate_factory("remembered")
    excluded = candidate_factory("excluded", country="RU")
    remaining = candidate_factory("remaining")
    instance = manager_factory([old])
    instance.auto_switch_best_enabled = auto_switch
    instance.subscription = [{"old": True}]
    instance.active_candidate_id = remembered.id
    instance.state["active_candidate_id"] = remembered.id
    instance.extract_candidates = lambda configs: [first, remembered, excluded, remaining]
    instance.choose_initial_candidate = lambda preferred=None: first
    instance.latencies = {old.id: {"status": "ok", "latency_ms": 50}}
    isolated_paths.SUBSCRIPTION_PATH.write_text(json.dumps(instance.subscription))
    attempted = []

    def start(candidate, *args, **kwargs):
        attempted.append(candidate.id)
        raise ProbeFailure("timeout")

    instance.start_initial_candidate = start
    with pytest.raises(ProbeFailure):
        instance.apply_subscription([{"new": True}], True, "", initial=True)

    assert attempted == (
        ["first", "remembered", "remaining"] if auto_switch else ["first"]
    )
    assert instance.subscription == [{"old": True}]
    assert instance.candidates == [old]
    assert json.loads(isolated_paths.SUBSCRIPTION_PATH.read_text()) == [{"old": True}]
    assert instance.latencies == {old.id: {"status": "ok", "latency_ms": 50}}
    assert "предыдущая рабочая" in instance.state["subscription_error"]


def test_startup_does_not_retry_unexpected_runtime_errors(
    manager_factory, candidate_factory,
):
    first = candidate_factory("first")
    second = candidate_factory("second")
    instance = manager_factory([first, second])
    attempted = []

    def start(candidate, *args, **kwargs):
        attempted.append(candidate.id)
        raise OSError("cannot write config")

    instance.start_initial_candidate = start
    with pytest.raises(OSError, match="cannot write"):
        instance.start_subscription_candidate(first, initial=True)
    assert attempted == ["first"]


@pytest.mark.parametrize('protocol', ['vless', 'vmess', 'trojan', 'shadowsocks', 'http', 'socks'])
def test_nested_subscription_remains_intact_with_flat_runtime(m, manager_factory, protocol):
    import copy
    key = 'vnext' if protocol in ('vless', 'vmess') else 'servers'
    endpoint = {'address': 'proxy.example', 'port': 443}
    if key == 'vnext':
        endpoint['users'] = [{'id': 'example-id', 'email': 'node'}]
    elif protocol in ('http', 'socks'):
        endpoint['users'] = [{'user': 'example-user', 'pass': 'example-pass'}]
    else:
        endpoint['password'] = 'example-pass'
    source = {'outbounds': [{'tag': 'one', 'protocol': protocol, 'settings': {key: [endpoint]},
                             'proxySettings': {'tag': 'direct'}, 'streamSettings': {'network': 'tcp'}}]}
    original = copy.deepcopy(source)
    app = manager_factory()
    adapted = app.patch_inbounds(source, test_port=12345)
    outbound = adapted['outbounds'][0]
    assert source == original
    assert 'proxySettings' not in outbound
    assert outbound['streamSettings'] == {'network': 'tcp', 'sockopt': {'dialerProxy': 'direct'}}
    assert outbound['settings'] == {
        **{k: v for k, v in endpoint.items() if k != 'users'},
        **endpoint.get('users', [{}])[0],
    }
    assert app.patch_inbounds(adapted, test_port=12345) == adapted
