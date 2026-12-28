from __future__ import annotations

import http.server
import json
import os
import socket
import socketserver
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from typing import Any, TYPE_CHECKING
from urllib.parse import parse_qs, urlparse
from . import common as xpm_common, conversion as xpm_conversion

if TYPE_CHECKING:
    from manager import XrayManager


class ServerLoggingMixin:
    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        xpm_common.log(f'request failed for {client_address}:\n{traceback.format_exc()}', error=True)


class ThreadingHTTPServer(ServerLoggingMixin, socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class WebHandler(http.server.BaseHTTPRequestHandler):
    server_version = f'XrayProxyManager/{xpm_common.ADDON_VERSION}'

    def __init__(self, manager: XrayManager, *args: Any, **kwargs: Any) -> None:
        self.manager = manager
        super().__init__(*args, **kwargs)

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def reject_untrusted_request(self) -> bool:
        # UI is loopback-only. Validate Host/Origin as well to reject browser
        # requests made through DNS rebinding or another website.
        host = self.headers.get('Host', '')
        accepted = {f'127.0.0.1:{self.manager.ui_port}', f'localhost:{self.manager.ui_port}'}
        origin = self.headers.get('Origin')
        if host not in accepted or (origin and origin != f'http://{host}'):
            self.send_error(403, 'Use the local Xray Proxy Manager address')
            return True
        return False

    def send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_download(
        self,
        body: bytes,
        filename: str,
        *,
        content_type: str = 'application/octet-stream',
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        self.send_header('Cache-Control', 'no-store')
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get('Content-Length') or 0)
        if length < 0 or length > 65536:
            raise ValueError('Request body exceeds 64 KiB')
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        payload = json.loads(raw.decode('utf-8'))
        return payload if isinstance(payload, dict) else {}

    def send_static(self, relative: str, content_type: str) -> None:
        path = (xpm_common.WEB_ROOT / relative).resolve()
        if xpm_common.WEB_ROOT.resolve() not in path.parents and path != xpm_common.WEB_ROOT.resolve():
            self.send_error(404)
            return
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            self.send_error(404)
            return
        if relative == 'index.html':
            snapshot = json.dumps(self.manager.status_payload(), ensure_ascii=False, separators=(',', ':'))
            # HTML parses script end tags even inside an application/json element.
            body = body.replace(b'<!--XPM_STATUS-->', snapshot.replace('<', r'\u003c').encode('utf-8'), 1)
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/') or '/'
        if self.reject_untrusted_request():
            return
        if path.endswith('/api/health'):
            health = self.manager.health_payload()
            self.send_json(health, 200 if health['ok'] else 503)
            return
        if path.endswith('/api/status'):
            self.send_json(self.manager.status_payload())
            return
        if path.endswith('/api/throughput'):
            self.send_json(self.manager.throughput_payload())
            return
        if path.endswith('/api/subscription/convert'):
            try:
                config, metadata = self.manager.sing_box_subscription()
                body = (json.dumps(config, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
                self.send_download(
                    body,
                    xpm_conversion.SING_BOX_DOWNLOAD_FILENAME,
                    content_type='application/json; charset=utf-8',
                    extra_headers={
                        'Profile-Title': xpm_conversion.SING_BOX_PROFILE_NAME,
                        'X-XPM-Converted-Count': str(metadata.get('converted_count') or 0),
                        'X-XPM-Skipped-Count': str(len(metadata.get('skipped') or [])),
                    },
                )
            except Exception as exc:
                xpm_common.log(f'sing-box conversion failed: {exc}', error=True)
                self.send_json({'ok': False, 'error': str(exc)}, 400)
            return
        if path.endswith('/api/log-settings'):
            self.send_json(self.manager.logging_settings_payload())
            return
        if path.endswith('/api/logs'):
            query = parse_qs(parsed.query)
            try:
                limit = int((query.get('limit') or [self.manager.logging_lines])[0])
            except (TypeError, ValueError):
                limit = self.manager.logging_lines
            lines, total = xpm_common.ui_log_snapshot(limit)
            self.send_json({
                'lines': lines,
                'count': len(lines),
                'total': total,
                'limit': max(1, min(limit, xpm_common.LOG_BUFFER_MAX_LINES)),
                'generated_at': xpm_common.now_ts(),
            })
            return
        if path.endswith('/app.js'):
            self.send_static('app.js', 'application/javascript; charset=utf-8')
            return
        if path.endswith('/style.css'):
            self.send_static('style.css', 'text/css; charset=utf-8')
            return
        if path.endswith('/favicon.svg'):
            self.send_static('favicon.svg', 'image/svg+xml')
            return
        self.send_static('index.html', 'text/html; charset=utf-8')

    def do_POST(self) -> None:
        if self.reject_untrusted_request():
            return
        path = urlparse(self.path).path.rstrip('/')
        try:
            payload = self.read_json()
            if path.endswith('/api/logs/open-folder'):
                self.send_json(self.manager.open_log_folder())
                return
            if path.endswith('/api/log-settings'):
                if set(payload) - {'logging_level', 'logging_lines', 'logging_file_enabled'}:
                    raise ValueError('Неизвестная настройка логов')
                result = self.manager.update_runtime_settings(payload)
                self.send_json({**result, **self.manager.logging_settings_payload()})
                return
            if (path.endswith(('/api/select', '/api/test', '/api/mode', '/api/preferences',
                               '/api/preferred-country', '/api/drain/stop', '/api/core/install'))
                    and getattr(self.manager, 'state', {}).get('jobs', {}).get('refresh', {}).get('startup')):
                self.send_json({'ok': False, 'error': 'Идёт стартовая проверка outbound'}, 409)
                return
            if path.endswith('/api/core/install'):
                self.manager.request_core_install(payload.get('version'))
                self.send_json({'ok': True}, 202)
                return
            if path.endswith('/api/select'):
                self.manager.select_candidate(str(payload.get('id') or ''))
                self.send_json({'ok': True})
                return
            if path.endswith('/api/test'):
                candidate_id = str(payload.get('id') or '')
                accepted = self.manager.request_latency_test([candidate_id] if candidate_id else None)
                self.send_json({'ok': accepted}, 202 if accepted else 409)
                return
            if path.endswith('/api/refresh'):
                accepted = self.manager.request_refresh()
                self.send_json({'ok': accepted}, 202 if accepted else 409)
                return
            if path.endswith('/api/mode'):
                desired = payload.get('dual_slot_enabled')
                if not isinstance(desired, bool):
                    raise ValueError('Не указан режим слотов')
                self.send_json(self.manager.set_slot_mode(desired))
                return
            if path.endswith('/api/preferred-country'):
                self.send_json(self.manager.set_preferred_country(payload.get('country')))
                return
            if path.endswith('/api/preferences'):
                self.send_json(self.manager.set_selection_preferences(
                    payload.get('country'),
                    payload.get('protocol'),
                ))
                return
            if path.endswith('/api/settings'):
                changes = payload.get('changes') if isinstance(payload.get('changes'), dict) else payload
                self.send_json(self.manager.update_runtime_settings(changes))
                return
            if path.endswith('/api/drain/stop'):
                stopped = self.manager.force_stop_draining_slot(str(payload.get('slot') or ''))
                self.send_json({'ok': True, 'slot': stopped})
                return
            self.send_json({'ok': False, 'error': 'not found'}, 404)
        except Exception as exc:
            xpm_common.log(f'web API error: {exc}', error=True)
            self.send_json({'ok': False, 'error': str(exc)}, 400)
