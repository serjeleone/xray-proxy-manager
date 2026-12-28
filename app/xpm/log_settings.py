"""User-facing logging preferences and GUI-session folder opening."""
from __future__ import annotations

import secrets
import time
from typing import Any
from . import common, persistence


class LogSettingsMixin:
    def logging_settings_payload(self) -> dict[str, Any]:
        with self.lock:
            return {'level': self.log_level, 'lines': self.logging_lines,
                    'file_enabled': self.logging_file_enabled,
                    'file_path': str(common.default_log_path())}

    def open_log_folder(self) -> dict[str, Any]:
        if not self.logging_file_enabled:
            raise ValueError('Сначала включите сохранение лога в файл и сохраните настройки')
        request_id = secrets.token_hex(12)
        persistence.atomic_write_json(common.WORKDIR / 'open-logs-request.json',
                                      {'id': request_id, 'requested_at': time.time()})
        # The existing helper runs in the user's GUI session and opens only
        # the fixed log directory. No arbitrary path or command comes from UI.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self.stop_event.wait(0.1):
            response = persistence.load_json(common.WORKDIR / 'open-logs-response.json', {})
            if isinstance(response, dict) and response.get('id') == request_id:
                if response.get('ok') is True:
                    return {'ok': True}
                raise RuntimeError(response.get('error') or 'Не удалось открыть папку в Finder')
        raise RuntimeError('Помощник macOS не отвечает. Войдите в учётную запись, из которой установлено приложение')
