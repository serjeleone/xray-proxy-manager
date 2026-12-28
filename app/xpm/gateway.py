"""Owned local sing-box process: stable mixed endpoint and connection tracking."""
from __future__ import annotations

import copy
import ipaddress
import secrets
import socket
import subprocess
import threading
import time
from typing import Any
from . import common, persistence


class GatewayMixin:
    def configure_gateway(self) -> None:
        self.proxy_listen_address = str(ipaddress.ip_address(
            str(self.options.get('proxy_listen_address') or '0.0.0.0')))
        self.proxy_port = common.bounded_int(self.options.get('proxy_port', 1080), 1024, 65535, 'proxy_port')
        self.gateway_api_port = common.bounded_int(self.options.get('gateway_api_port', 19090), 1024, 65535, 'gateway_api_port')
        ports = [self.proxy_port, self.gateway_api_port, self.ui_port, self.socks_tcp_a, self.socks_tcp_b]
        if len(set(ports)) != len(ports) or any(not 1024 <= p <= 65535 for p in ports):
            raise ValueError('Proxy, UI, internal slot and gateway API ports must be distinct and >= 1024')
        cidrs = self.options.get('proxy_allowed_cidrs', ['127.0.0.0/8', '::1/128', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7'])
        if not isinstance(cidrs, list) or not cidrs:
            raise ValueError('proxy_allowed_cidrs must be a nonempty list')
        self.proxy_allowed_cidrs = [str(ipaddress.ip_network(str(c), strict=False)) for c in cidrs]
        self.selector_control_enabled = True
        self.selector_api_url = f'http://127.0.0.1:{self.gateway_api_port}'
        self.selector_api_secret = secrets.token_urlsafe(32)
        self.selector_tag = 'xray-active'
        self.selector_status_interval_seconds = 5
        self.gateway_process: subprocess.Popen[str] | None = None
        self.gateway_lock = threading.Lock()
        self.initialization_done = threading.Event()
        self.connection_state = {'connections_available': False, 'established_connections': 0, 'updated_at': None}
        self.exit_code = 0

    def gateway_config(self) -> dict[str, Any]:
        inbound: dict[str, Any] = {
            'type': 'mixed', 'tag': 'proxy-in', 'listen': self.proxy_listen_address,
            'listen_port': self.proxy_port,
        }
        if self.proxy_username:
            inbound['users'] = [{'username': self.proxy_username, 'password': self.proxy_password}]
        outbounds = []
        for tag in common.SLOT_TAGS:
            outbound = {'type': 'socks', 'tag': tag, 'server': '127.0.0.1',
                        'server_port': self.slots[tag].socks_tcp, 'version': '5'}
            if self.proxy_username:
                outbound.update(username=self.proxy_username, password=self.proxy_password)
            outbounds.append(outbound)
        outbounds.append({'type': 'selector', 'tag': self.selector_tag,
                          'outbounds': list(common.SLOT_TAGS), 'default': self.active_slot_tag,
                          'interrupt_exist_connections': False})
        return {
            'log': {'level': 'debug', 'timestamp': False},
            'inbounds': [] if getattr(self, 'wifi_paused', False) else [inbound], 'outbounds': outbounds,
            'route': {'rules': [{'source_ip_cidr': self.proxy_allowed_cidrs,
                                'invert': True, 'action': 'reject'}],
                      'final': self.selector_tag},
            'experimental': {'clash_api': {'external_controller': f'127.0.0.1:{self.gateway_api_port}',
                                           'secret': self.selector_api_secret}},
        }

    def gateway_running(self) -> bool:
        return self.gateway_process is not None and self.gateway_process.poll() is None

    def log_gateway_output(self, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            common.log(line.rstrip(), prefix='[sing-box]')

    def start_gateway(self) -> None:
        with self.gateway_lock:
            if self.stop_event.is_set() or self.gateway_running():
                return
            path = common.WORKDIR / 'sing-box.json'
            persistence.atomic_write_json(path, self.gateway_config())
            checked = subprocess.run([common.SING_BOX_BIN, 'check', '-c', str(path)],
                                     capture_output=True, text=True, timeout=15)
            if checked.returncode:
                raise RuntimeError(f'Invalid local gateway config: {checked.stderr}')
            process = subprocess.Popen([common.SING_BOX_BIN, 'run', '-c', str(path)],
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, bufsize=1)
            self.gateway_process = process
            threading.Thread(target=self.log_gateway_output, args=(process,), daemon=True).start()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not self.stop_event.is_set():
                if process.poll() is not None:
                    break
                try:
                    # A successful authenticated request also proves this is our
                    # process, not an unrelated listener occupying the API port.
                    current = self.selector_status()
                    if current == self.active_slot_tag:
                        self.refresh_selector_status()
                        common.log('local gateway ready; proxy port disabled by Wi-Fi policy' if getattr(self, 'wifi_paused', False)
                                   else f'local mixed proxy ready on {self.proxy_listen_address}:{self.proxy_port}')
                        return
                except Exception:
                    pass
                self.stop_event.wait(0.1)
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            raise RuntimeError('Local sing-box did not start; check log and port availability')

    def stop_gateway(self) -> None:
        with self.gateway_lock:
            process = self.gateway_process
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            self.gateway_process = None

    def gateway_monitor_loop(self) -> None:
        while not self.stop_event.wait(2):
            if self.gateway_running():
                continue
            with self.lock:
                self.selector_state.update(available=False, connections_supported=False)
                self.connection_state.update(connections_available=False, established_connections=0)
            try:
                # Never restart with a stale selector target during a switch.
                with self.switch_lock:
                    self.start_gateway()
            except Exception as exc:
                common.log(f'local gateway restart failed: {exc}', error=True)
                self.stop_event.wait(5)

    def connection_indicator_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                connections = self.selector_connections(timeout=2)
                count = sum(1 for c in connections if
                            any(tag in (c.get('chains') or []) for tag in common.SLOT_TAGS))
                with self.lock:
                    self.connection_state.update(connections_available=True,
                                                 established_connections=count, updated_at=common.now_ts())
            except Exception:
                with self.lock:
                    self.connection_state.update(connections_available=False,
                                                 established_connections=0, updated_at=common.now_ts())
            self.stop_event.wait(1)

    def proxy_status_payload(self) -> dict[str, Any]:
        with self.lock:
            result = copy.deepcopy(self.connection_state)
            # Do not retain a stale Play indication when the polling thread stalls.
            if time.time() - (result['updated_at'] or 0) > 5:
                result.update(connections_available=False, established_connections=0)
            result.update(port=self.proxy_port, listen_address=self.proxy_listen_address,
                          paused_by_wifi=getattr(self, 'wifi_paused', False),
                          gateway_running=self.gateway_running(),
                          gateway_pid=self.gateway_process.pid if self.gateway_running() else None)
            return result

    def startup_recovery_loop(self) -> None:
        while not self.stop_event.wait(30):
            if not self.initialization_done.is_set() or not self.subscription_url:
                continue
            with self.lock:
                recover = (not self.slots[self.active_slot_tag].running()
                           and not self.state['jobs']['refresh'].get('running')
                           and not self.switch_lock.locked())
            if recover:
                self.request_refresh()
