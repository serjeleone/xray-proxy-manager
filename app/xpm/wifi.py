"""Wi-Fi policy; SSIDs are supplied by an authorized per-user macOS app."""
from __future__ import annotations

import copy
import time
from typing import Any
from . import common, persistence


def normalize_ssids(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError('Укажите не более 64 Wi-Fi-сетей, каждую с новой строки')
    result: list[str] = []
    for ssid in value:
        if not isinstance(ssid, str):
            raise ValueError('Название Wi-Fi-сети должно быть строкой')
        if not ssid:
            continue
        if len(ssid.encode('utf-8')) > 32 or any(ord(c) < 32 or ord(c) == 127 for c in ssid):
            raise ValueError('SSID: до 32 байт UTF-8, без переносов строк и управляющих символов')
        if ssid not in result:
            result.append(ssid)
    return result


def evaluate_wifi(enabled: bool, excluded: list[str], sample: Any, now: float) -> dict[str, Any]:
    result: dict[str, Any] = {'paused': False, 'available': False, 'ssids': [], 'matched': [],
                              'reason': '', 'error': ''}
    if not enabled:
        return result
    try:
        if not isinstance(sample, dict) or sample.get('enabled') is not True:
            raise ValueError('Ожидание Wi-Fi-помощника в пользовательской сессии')
        stamp = sample.get('updated_at')
        if not isinstance(stamp, (int, float)) or not -5 <= now - stamp <= 15:
            raise ValueError('Wi-Fi-помощник не отвечает; войдите в свою учётную запись macOS')
        if sample.get('available') is not True:
            raise ValueError(str(sample.get('error') or 'Название Wi-Fi-сети недоступно'))
        ssids = normalize_ssids(sample.get('ssids'))
        if any(s.casefold() in {'<redacted>', '<hidden>', '(null)'} for s in ssids):
            raise ValueError('macOS скрывает имя Wi-Fi-сети; проверьте разрешение на геолокацию')
        result.update(available=True, ssids=ssids)
        result['matched'] = [s for s in ssids if s in excluded]
        if result['matched']:
            result.update(paused=True, reason='excluded_network')
    except (ValueError, TypeError) as exc:
        # Never silently route through an excluded network when its identity
        # cannot be read, including before login and after the helper exits.
        result.update(paused=bool(excluded), reason='wifi_unavailable', error=str(exc))
    return result


class WifiMixin:
    def configure_wifi(self) -> None:
        self.wifi_paused = False
        self.wifi_state = evaluate_wifi(False, [], None, time.time())

    def refresh_wifi_policy(self, *, restart_gateway: bool = True) -> None:
        with self.switch_lock:
            with self.lock:
                enabled = self.wifi_pause_enabled
                excluded = list(self.wifi_pause_ssids)
            request = {'enabled': bool(enabled)}
            request_path = common.WORKDIR / 'wifi-request.json'
            if persistence.load_json(request_path, {}) != request:
                persistence.atomic_write_json(request_path, request)
            sample = persistence.load_json(common.WORKDIR / 'wifi-status.json', {})
            decision = evaluate_wifi(enabled, excluded, sample, time.time())
            with self.lock:
                changed = self.wifi_paused != decision['paused']
                self.wifi_paused = decision['paused']
                self.wifi_state = decision
            if changed:
                common.log('Wi-Fi policy: proxy paused' if decision['paused'] else 'Wi-Fi policy: proxy resumed')
                if restart_gateway:
                    # Recreate the owned gateway without its mixed inbound.
                    # This closes existing client flows and port 1080 while
                    # keeping the selector API and normal Xray management.
                    self.stop_gateway()
                    with self.lock:
                        self.connection_state.update(connections_available=False, established_connections=0)
                    self.start_gateway()

    def wifi_policy_loop(self) -> None:
        while not self.stop_event.wait(2):
            try:
                self.refresh_wifi_policy()
            except Exception as exc:
                common.log(f'Wi-Fi policy update failed: {exc}', error=True)

    def wifi_status_payload(self) -> dict[str, Any]:
        with self.lock:
            result = copy.deepcopy(self.wifi_state)
            result.update(enabled=self.wifi_pause_enabled, excluded_ssids=list(self.wifi_pause_ssids))
            return result
