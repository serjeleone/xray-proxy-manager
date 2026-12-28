from __future__ import annotations

import copy
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
import hashlib
import http.server
import ipaddress
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, quote, urlparse
from xpm import common, config, conversion, core_updates, drain, errors, identity, models, gateway, persistence, probing, runtime, selector, settings, stats, status, subscription, switch_history, switching, web, wifi, log_settings


class XrayManager(
    core_updates.CoreUpdatesMixin,
    drain.DrainMixin,
    gateway.GatewayMixin,
    wifi.WifiMixin,
    log_settings.LogSettingsMixin,
    persistence.PersistenceMixin,
    probing.ProbingMixin,
    runtime.RuntimeMixin,
    selector.SelectorMixin,
    settings.SettingsMixin,
    stats.StatsMixin,
    status.StatusMixin,
    subscription.SubscriptionMixin,
    switch_history.SwitchHistoryMixin,
    switching.SwitchingMixin,

):
    def __init__(self) -> None:
        common.WORKDIR.mkdir(parents=True, exist_ok=True)
        persistence.cleanup_atomic_temporary_files()
        # Remove the invalidly named temporary file left by 0.3.0, if present.
        common.CONFIG_PATH.with_suffix('.json.new').unlink(missing_ok=True)

        base_options = persistence.load_json(common.OPTIONS_PATH, {})
        runtime_options = persistence.load_json(common.RUNTIME_OPTIONS_PATH, {})
        if not isinstance(base_options, dict):
            base_options = {}
        if not isinstance(runtime_options, dict):
            runtime_options = {}

        base_changed = common.migrate_auto_switch_excluded_option(base_options)
        base_changed = common.migrate_test_url_options(base_options) or base_changed
        runtime_changed = common.migrate_auto_switch_excluded_option(runtime_options)
        runtime_changed = common.migrate_test_url_options(runtime_options) or runtime_changed
        for retired_key in common.RETIRED_OPTION_KEYS:
            if retired_key in base_options:
                base_options.pop(retired_key, None)
                base_changed = True
            if retired_key in runtime_options:
                runtime_options.pop(retired_key, None)
                runtime_changed = True
        if runtime_changed:
            persistence.atomic_write_json(common.RUNTIME_OPTIONS_PATH, runtime_options)

        self.options: dict[str, Any] = copy.deepcopy(base_options)
        base_snapshot = runtime_options.get('_base_options', {})
        if not isinstance(base_snapshot, dict):
            base_snapshot = {}
        for key in common.RUNTIME_SETTING_KEYS:
            if key in runtime_options:
                if (key in base_options
                        and (key not in base_snapshot or base_options[key] != base_snapshot[key])
                        and base_options[key] != runtime_options[key]):
                    # A later edit in options.json takes precedence over a
                    # saved UI override from an earlier application session.
                    # Legacy overrides have no baseline; do not let them
                    # silently replace values explicitly saved in options.json.
                    runtime_options.pop(key)
                    runtime_changed = True
                else:
                    self.options[key] = runtime_options[key]
        if runtime_changed:
            persistence.atomic_write_json(common.RUNTIME_OPTIONS_PATH, runtime_options)

        self.subscription_url = str(self.options.get('subscription_url') or '').strip()
        self.config_index = int(self.options.get('config_index', 0) or 0)
        self.socks_tcp_a = int(self.options.get('socks_tcp_a', 10808))
        self.socks_tcp_b = int(
            self.options.get('socks_tcp_b', common.DEFAULT_SOCKS_TCP_B)
        )
        self.ui_port = common.bounded_int(
            self.options.get('ui_port', common.DEFAULT_UI_PORT), 1, 65535, 'ui_port'
        )
        # SOCKS5 UDP relay always uses the same port number as TCP.
        self.socks_udp_a = True
        self.socks_udp_b = True
        self.dual_slot_enabled = common.to_bool(self.options.get('dual_slot_enabled', True))
        self.override_inbounds = True
        self.proxy_username = str(self.options.get('proxy_username') or '')
        self.proxy_password = str(self.options.get('proxy_password') or '')
        self.disable_observatory = True
        self.log_level = common.normalize_log_level(self.options.get('logging_level', 'info'))
        self.user_agent = str(self.options.get('user_agent') or 'Xray Proxy Manager macOS')
        self.validate_tags = True
        self.auto_fix_tags = True
        self.auto_add_proxy_direct = True
        self.restart_on_runtime_error = True
        self.latency_test_timeout_seconds = max(3, int(self.options.get('latency_test_timeout_seconds', 12) or 12))
        self.latency_test_parallelism = common.bounded_int(
            self.options.get('latency_test_parallelism', 0), -1, 32, 'latency_test_parallelism'
        )
        self.primary_test_url, self.secondary_test_url = common.resolve_test_urls(self.options)
        if (
            str(base_options.get('primary_test_url') or '').strip() != self.primary_test_url
            or str(base_options.get('secondary_test_url') or '').strip()
            != self.secondary_test_url
        ):
            base_options['primary_test_url'] = self.primary_test_url
            base_options['secondary_test_url'] = self.secondary_test_url
            base_changed = True
        self.options['primary_test_url'] = self.primary_test_url
        self.options['secondary_test_url'] = self.secondary_test_url
        for legacy_key in common.LEGACY_SECONDARY_TEST_KEYS:
            self.options.pop(legacy_key, None)

        self.configure_gateway()
        self.drain_quiet_seconds = max(5, int(self.options.get('drain_quiet_seconds', 30) or 30))
        self.drain_poll_interval_seconds = max(1, int(
            self.options.get('drain_poll_interval_seconds', 2) or 2
        ))
        self.drain_timeout_minutes = max(
            0, int(self.options.get('drain_timeout_minutes', 0) or 0)
        )

        self.auto_checker_enabled = True
        self.auto_switch_best_enabled = True
        self.switching_preset = 'smooth'
        self.auto_switch_preferred_country = ''
        self.auto_switch_preferred_protocol = ''
        self.auto_switch_excluded = 'RU'
        self.auto_switch_min_ping_delta_ms = 100
        self.auto_check_interval_seconds = 60
        self.auto_check_failures = 3
        self.auto_check_max_latency_ms = 500
        self.auto_best_check_interval_seconds = 600
        self.auto_check_timeout_seconds = max(3, int(self.options.get('auto_check_timeout_seconds', 12) or 12))
        self.update_interval_hours = 1
        self.ui_sort = 'ping-asc'
        self.ui_protocol_filter = 'all'
        self.ui_max_ping_ms = 1000
        self.ui_hide_unavailable = False
        self.ui_hide_excluded = True
        self._apply_runtime_values(self.options)

        if bool(self.proxy_username) != bool(self.proxy_password):
            raise RuntimeError('proxy_username and proxy_password must be set together, or both left empty.')
        if not common.SAFE_RULE_RE.fullmatch(self.selector_tag):
            raise RuntimeError('selector_tag contains unsupported characters.')
        if self.socks_tcp_b == self.socks_tcp_a:
            raise RuntimeError('socks_tcp_b must differ from socks_tcp_a.')
        if self.ui_port in {self.socks_tcp_a, self.socks_tcp_b}:
            raise RuntimeError('ui_port must differ from both SOCKS slot ports.')
        self.lock = threading.RLock()
        self.switch_history = switch_history.SwitchHistory(common.WORKDIR / 'switch-history.json')
        self.panel_events = deque(maxlen=12)
        self.switch_lock = threading.Lock()
        self.subscription_apply_lock = threading.Lock()
        self.options_sync_lock = threading.Lock()
        self.waiting_for_first_outbound = True
        self.stop_event = threading.Event()
        self.settings_event = threading.Event()
        self.preference_scan_generation = 0
        self.subscription: list[dict[str, Any]] = []
        self.candidates: list[models.Candidate] = []
        self.active_candidate_id = ''
        self.active_slot_tag = 'xray-a'
        self.switch_generation = 0
        self.manual_generation = 0
        self.latency_versions: dict[str, int] = {}
        self.selector_reconciliation_pending = False
        self.slots: dict[str, models.XraySlot] = {
            'xray-a': models.XraySlot(
                tag='xray-a',
                socks_tcp=self.socks_tcp_a,
                socks_udp=self.socks_udp_a,
                config_path=common.SLOT_CONFIG_PATHS['xray-a'],
            ),
            'xray-b': models.XraySlot(
                tag='xray-b',
                socks_tcp=self.socks_tcp_b,
                socks_udp=self.socks_udp_b,
                config_path=common.SLOT_CONFIG_PATHS['xray-b'],
            ),
        }
        self.state = persistence.load_json(common.STATE_PATH, {
            'active_candidate_id': '',
            'active_slot_tag': 'xray-a',
            'subscription_updated_at': None,
            'subscription_last_attempt_at': None,
            'subscription_last_success_at': None,
            'subscription_last_error_at': None,
            'subscription_error': '',
            'subscription_consecutive_failures': 0,
            'last_switch_at': None,
            'last_switch_reason': '',
            'last_switch_source': '',
            'auto_check_failures': 0,
            'auto_check_last_at': None,
            'auto_best_check_last_at': None,
            'auto_check_last_error': '',
            'jobs': {},
        })
        if not isinstance(self.state, dict):
            self.state = {}
        self.state.setdefault('jobs', {})
        self.state['jobs']['latency'] = {'running': False, 'progress': 0, 'total': 0, 'message': ''}
        self.state['jobs']['refresh'] = {'running': False, 'message': ''}
        self.state['jobs']['switch'] = {'running': False, 'message': ''}
        self.latencies = persistence.load_json(common.LATENCY_PATH, {})
        if not isinstance(self.latencies, dict):
            self.latencies = {}
        self.latency_checking_ids: set[str] = set()
        self.pending_subscription_check_generation: int | None = None
        self.active_candidate_id = str(self.state.get('active_candidate_id') or '')
        remembered_slot = str(self.state.get('active_slot_tag') or 'xray-a')
        self.active_slot_tag = (
            remembered_slot if self.dual_slot_enabled and remembered_slot in common.SLOT_TAGS else 'xray-a'
        )
        self.started_at = common.now_ts()
        self.next_update_at = (
            common.now_ts() + self.update_interval_hours * 3600
            if self.update_interval_hours > 0 else None
        )
        self.servers: list[socketserver.BaseServer] = []
        self._xray_version_cache = ''
        self.selector_state: dict[str, Any] = {
            'configured': self.selector_control_enabled,
            'available': False,
            'current': '',
            'error': '',
            'connections_supported': False,
            'last_checked_at': None,
        }
        self.throughput_state: dict[str, Any] = {
            'available': False,
            'slot': self.active_slot_tag,
            'bytes_per_second': 0.0,
            'megabytes_per_second': 0.0,
            'updated_at': None,
            'error': '',
        }
        self._throughput_last_slot = ''
        self._throughput_last_sample_at: float | None = None
        self._throughput_last_process = None
        self._throughput_last_generation = None
        self._throughput_download_bytes = 0
        self._throughput_connection_download_bytes: dict[str, int] = {}
        self.socks_listen_address = '127.0.0.1'
        self.socks_allowed_cidrs = ['127.0.0.0/8']
        self.configure_wifi()
        if base_changed:
            persistence.atomic_write_json(common.OPTIONS_PATH, base_options)

    def startup_step(self, stage: int, detail: str = '') -> None:
        titles = ('Подготовка приложения', 'Загрузка подписки', 'Выбор рабочего outbound', 'Проверка маршрутизации')
        with self.lock:
            job = self.state['jobs']['refresh']
            if job.get('startup'):
                job.update(stage=stage, message=titles[stage - 1], detail=detail)

    def initialize(self) -> None:
        self.startup_step(2)
        cached = self.load_cached_subscription()
        if cached:
            with self.lock:
                self.subscription = cached
                self.candidates = self.extract_candidates(cached)
        try:
            self.refresh_subscription_sync(initial=True)
        except Exception as exc:
            common.log(f'initial subscription update failed: {exc}', error=True)
            self.startup_step(3, 'Проверка сохранённой конфигурации')
            if cached and self.candidates:
                candidate = self.choose_initial_candidate()
                try:
                    self.restart_xray_for(
                        candidate,
                        'cached subscription fallback',
                        source='cached_subscription_fallback',
                    )
                except Exception as cached_error:
                    common.log(f'cached subscription could not be applied: {cached_error}', error=True)
                    restored, restored_candidate = self.restore_last_good()
                    if not restored:
                        raise
                    if restored_candidate:
                        self.log_switch_request(
                            restored_candidate,
                            'last_good_recovery',
                            'last-good recovery',
                        )
                        self.start_initial_candidate(
                            restored_candidate,
                            'last-good recovery',
                            source='last_good_recovery',
                        )
                    else:
                        self.active_candidate_id = ''
                        self.save_state()
                        self.start_xray()
            else:
                restored, restored_candidate = self.restore_last_good()
                if not restored:
                    raise
                if restored_candidate:
                    self.log_switch_request(
                        restored_candidate,
                        'last_good_recovery',
                        'last-good recovery',
                    )
                    self.start_initial_candidate(
                        restored_candidate,
                        'last-good recovery',
                        source='last_good_recovery',
                    )
                else:
                    self.active_candidate_id = ''
                    self.save_state()
                    self.start_xray()
        # Also migrate when startup recovered from the cached subscription.
        with self.lock:
            if self.prune_candidate_cache():
                self.save_latencies()
                self.save_state()

    def initialize_in_background(self) -> None:
        try:
            while not self.stop_event.is_set():
                try:
                    self.startup_step(1, 'Проверка исключений Wi-Fi')
                    self.refresh_wifi_policy(restart_gateway=False)
                    self.startup_step(1, 'Запуск локального прокси')
                    self.start_gateway()
                    break
                except Exception as exc:
                    common.log(f'local gateway startup failed: {exc}', error=True)
                    self.startup_step(1, 'Не удалось запустить локальный прокси. Повтор через 10 секунд')
                    if self.stop_event.wait(10):
                        return
            if self.stop_event.is_set():
                return
            self.restore_core()
            threading.Thread(target=self.core_update_loop, daemon=True).start()
            for target in (self.auto_checker_loop, self.periodic_update_loop,
                           self.xray_monitor_loop, self.drain_monitor_loop,
                           self.selector_status_loop, self.active_throughput_loop,
                           self.gateway_monitor_loop, self.connection_indicator_loop,
                           self.startup_recovery_loop, self.wifi_policy_loop):
                threading.Thread(target=target, daemon=True).start()
            if self.subscription_url:
                try:
                    self.initialize()
                except Exception:
                    if not self.active_core or any(slot.running() for slot in self.slots.values()):
                        raise
                    common.log('Startup failed, trying bundled Xray-core', error=True)
                    self.commit_core(None)
                    self.cleanup_after_update()
                    self.initialize()
                self.startup_step(4)
                self.refresh_selector_status()
                if self.auto_checker_enabled and not self.stop_event.is_set():
                    self.request_latency_test(None, switch_to_best=self.auto_switch_best_enabled, source='startup')
            else:
                common.log(f'Open http://127.0.0.1:{self.ui_port} and enter a subscription URL.')
        except Exception as exc:
            common.log(f'initialization deferred; UI remains available: {exc}', error=True)
            with self.lock:
                self.state['subscription_error'] = str(exc)
                self.state['subscription_last_error_at'] = common.now_ts()
                self.save_state()
        finally:
            with self.lock:
                self.state['jobs']['refresh'] = {'running': False, 'startup': False, 'message': ''}
            self.initialization_done.set()

    def run(self) -> None:
        with self.lock:
            self.state['jobs']['refresh'].update(running=True, startup=True)
            self.startup_step(1)
        handler_factory = lambda *args, **kwargs: web.WebHandler(self, *args, **kwargs)
        ui_server = web.ThreadingHTTPServer(('127.0.0.1', self.ui_port), handler_factory)
        self.servers.append(ui_server)
        threading.Thread(target=ui_server.serve_forever, daemon=True).start()
        common.log(f'web UI: http://127.0.0.1:{self.ui_port}; proxy: {self.proxy_listen_address}:{self.proxy_port}')
        threading.Thread(target=self.initialize_in_background, daemon=True).start()
        while not self.stop_event.wait(1):
            pass

    def shutdown(self) -> None:
        self.stop_event.set()
        self.settings_event.set()
        for server in list(self.servers):
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        self.servers.clear()
        self.stop_xray()
        self.stop_gateway()


def main() -> int:
    manager: XrayManager | None = None
    previous_thread_hook = threading.excepthook

    def handle_thread_exception(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        detail = ''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        name = args.thread.name if args.thread else 'unknown'
        common.log(f'uncaught exception in thread {name}:\n{detail}', error=True)

    threading.excepthook = handle_thread_exception
    try:
        manager = XrayManager()
        common.configure_logging(manager.options)

        def handle_signal(_signum: int, _frame: Any) -> None:
            if manager:
                manager.stop_event.set()
                manager.settings_event.set()

        signal.signal(signal.SIGTERM, handle_signal)
        signal.signal(signal.SIGINT, handle_signal)
        manager.run()
        return manager.exit_code
    except Exception as exc:
        common.log(f'fatal error: {exc}\n{traceback.format_exc()}', error=True)
        return 1
    finally:
        try:
            if manager:
                manager.shutdown()
        finally:
            threading.excepthook = previous_thread_hook


if __name__ == '__main__':
    raise SystemExit(main())
