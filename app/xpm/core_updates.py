"""Verified XTLS releases. Only a successfully switched core becomes the default."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import common, persistence

RELEASE_API = 'https://api.github.com/repos/XTLS/Xray-core/releases/latest'
DOWNLOAD = 'https://github.com/XTLS/Xray-core/releases/download'
VERSION = r'[0-9]{1,4}\.[0-9]{1,2}\.[0-9]{1,2}'
MAX_BINARY = 128 * 1024 * 1024


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    digest: str


@dataclass(frozen=True)
class Core:
    version: str
    binary: Path
    digest: str


def version_key(version: str) -> tuple[int, ...]:
    if not re.fullmatch(VERSION, version):
        raise ValueError('Некорректная версия Xray-core')
    return tuple(map(int, version.split('.')))


def banner_version(banner: str) -> str:
    match = re.match(rf'Xray ({VERSION})(?:\s|$)', banner)
    if not match:
        raise ValueError('Не удалось определить версию Xray-core')
    return match[1]


def download(url: str, limit: int, timeout: int, output=None) -> bytes:
    return subprocess.run(
        [common.CURL_BIN, '-q', '--fail', '--silent', '--show-error', '--location',
         '--proto', '=https', '--proto-redir', '=https', '--max-redirs', '4',
         '--connect-timeout', '15', '--max-time', str(timeout), '--max-filesize', str(limit),
         '--user-agent', 'Xray-Proxy-Manager/' + common.ADDON_VERSION, url],
        stdout=output or subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=timeout + 5,
    ).stdout or b''


def latest_release() -> Release:
    data = json.loads(download(RELEASE_API, 2 * 1024 * 1024, 30))
    tag = data.get('tag_name', '')
    if data.get('draft') or data.get('prerelease') or not re.fullmatch('v' + VERSION, tag):
        raise ValueError('Ожидался стабильный релиз Xray-core')
    arch = {'x86_64': '64', 'amd64': '64', 'aarch64': 'arm64-v8a', 'arm64': 'arm64-v8a'}[platform.machine()]
    name = f'Xray-macos-{arch}.zip'
    url = f'{DOWNLOAD}/{tag}/{name}'
    for asset in data['assets']:
        if asset.get('name') == name and asset.get('browser_download_url') == url:
            digest = asset.get('digest') or ''
            if re.fullmatch('sha256:[0-9a-f]{64}', digest):
                return Release(tag[1:], url, digest[7:])
    raise ValueError(f'В релизе отсутствует {name} с SHA-256')


def sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verified_core(path: Path, version: str, digest: str) -> Core:
    if sha256(path) != digest:
        raise ValueError('Не совпадает SHA-256 файла Xray-core')
    path.chmod(0o700)
    banner = subprocess.run([str(path), 'version'], capture_output=True, text=True,
                            timeout=10, check=True).stdout
    if banner_version(banner) != version:
        raise ValueError('Версия ядра отличается от версии релиза')
    return Core(version, path, digest)


class CoreUpdatesMixin:
    active_core: Core | None = None
    available_core: Release | None = None
    installing_core = False

    @property
    def xray_binary(self) -> str:
        core = self.active_core
        return str(core.binary) if core else common.XRAY_BIN

    @property
    def core_manifest(self) -> Path:
        return self.core_directory() / 'current.json'

    @staticmethod
    def core_signature(version: str, digest: str) -> str:
        # A local signing key is private to this installation. A writer to
        # app_config must not be able to replace both the binary and its hash.
        key_path = common.OPTIONS_PATH.with_name('.xpm-key')
        if not key_path.exists():
            persistence.atomic_write_json(key_path, os.urandom(32).hex())
        key = bytes.fromhex(persistence.load_json(key_path, ''))
        if len(key) != 32:
            raise ValueError('Некорректный ключ проверки')
        return hmac.digest(key, f'{version}:{digest}'.encode(), 'sha256').hex()

    def core_directory(self) -> Path:
        folder = common.WORKDIR / 'xray-core'
        if folder.is_symlink():
            raise ValueError('Недопустимый каталог Xray-core')
        folder.mkdir(mode=0o700, exist_ok=True)
        return folder

    def runtime_directory(self) -> Path:
        if not hasattr(self, '_core_runtime'):
            self._core_runtime = tempfile.TemporaryDirectory(prefix='xpm-core-')
        return Path(self._core_runtime.name)

    def restore_core(self) -> None:
        try:
            if not (common.WORKDIR / 'xray-core').exists():
                return
            record = persistence.load_json(self.core_manifest, None)
            if not record:
                if not self.core_manifest.exists():
                    self.clean_core_files()
                return
            version, digest = record['version'], record['sha256']
            if not hmac.compare_digest(self.core_signature(version, digest), record['signature']):
                raise ValueError('Повреждены сведения об установленном ядре')
            if version_key(version) <= version_key(banner_version(self.xray_version())):
                self.core_manifest.unlink()
                self.clean_core_files()
                return
            source = self.core_directory() / f'xray-{version}'
            if source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_BINARY:
                raise ValueError('Повреждён или отсутствует сохранённый Xray-core')
            # Verify a private copy before executing anything from app_config.
            binary = self.runtime_directory() / source.name
            shutil.copyfile(source, binary)
            core = verified_core(binary, version, digest)
            if common.CONFIG_PATH.exists():
                self.test_core_config(core, common.CONFIG_PATH)
            self.active_core = core
            self._xray_version_cache = ''
            self.clean_core_files()
            common.log(f'using installed Xray-core {version}')
        except Exception as exc:
            common.log(f'cannot restore installed Xray-core: {exc}', error=True)

    def store_binary(self, core: Core) -> None:
        folder = self.core_directory()
        with tempfile.NamedTemporaryFile(dir=folder, prefix='.install-', delete=False) as out:
            temp = Path(out.name)
            try:
                with core.binary.open('rb') as src:
                    shutil.copyfileobj(src, out)
                out.flush()
                os.fsync(out.fileno())
                temp.replace(folder / core.binary.name)
            finally:
                temp.unlink(missing_ok=True)

    def stage_core(self, release: Release) -> Core:
        runtime = self.runtime_directory()
        with tempfile.TemporaryDirectory(dir=runtime) as work:
            archive = Path(work) / 'release.zip'
            with archive.open('wb') as out:
                download(release.url, 64 * 1024 * 1024, 180, out)
            if sha256(archive) != release.digest:
                raise ValueError('Не совпадает SHA-256 архива Xray-core')
            binary = Path(work) / 'xray'
            with zipfile.ZipFile(archive) as package:
                info = package.getinfo('xray')
                if not 0 < info.file_size <= MAX_BINARY:
                    raise ValueError('Некорректный размер Xray-core')
                with package.open(info) as src, binary.open('wb') as out:
                    shutil.copyfileobj(src, out)
            digest = sha256(binary)
            target = runtime / f'xray-{release.version}'
            binary.replace(target)
            core = verified_core(target, release.version, digest)
            self.store_binary(core)
            return core

    @staticmethod
    def test_core_config(core: Core, config: Path) -> None:
        result = subprocess.run([str(core.binary), 'run', '-test', '-config', str(config)],
                                capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError('Новое ядро отклонило конфигурацию Xray')

    def commit_core(self, core: Core | None) -> None:
        if core == self.active_core:
            return
        if core:
            if not (self.core_directory() / core.binary.name).exists():
                self.store_binary(core)  # A still-draining slot won a late rollback.
            persistence.atomic_write_json(self.core_manifest, {
                'version': core.version, 'sha256': core.digest,
                'signature': self.core_signature(core.version, core.digest),
            })
        else:
            self.core_manifest.unlink(missing_ok=True)
        self.active_core = core
        self._xray_version_cache = ''
        if core and self.available_core and self.available_core.version == core.version:
            self.available_core = None
        common.log(f'activated Xray-core {core.version if core else "from image"}')

    def restore_slot_core(self, slot) -> None:
        if slot.core != self.active_core:
            self.commit_core(slot.core)
            self.cleanup_after_update()
            self.notify_panel('Не удалось применить обновление Xray-core. Восстановлена предыдущая версия.', True)

    def clean_core_files(self) -> None:
        # Only the current release persists. A running previous slot keeps
        # its private executable until it finishes draining or is rolled back.
        with self.lock:
            keep = {self.active_core.binary.name} if self.active_core else set()
            running = {s.core.binary.name for s in self.slots.values() if s.core and s.running()}
            for folder, retained in ((self.core_directory(), keep), (self.runtime_directory(), keep | running)):
                for path in folder.iterdir():
                    if path.is_symlink() or not path.is_file() or path.name in retained:
                        continue
                    if re.fullmatch('xray-' + VERSION, path.name) or re.fullmatch(r'\.install-[a-z0-9_]{8}', path.name):
                        path.unlink(missing_ok=True)

    def cleanup_after_update(self) -> None:
        try:
            self.clean_core_files()
        except Exception as exc:
            common.log(f'Xray-core cleanup failed: {exc}', error=True)

    def install_core(self, release: Release) -> None:
        try:
            core = self.stage_core(release)
            with self.subscription_apply_lock:
                with self.lock:
                    slot = self.slots[self.active_slot_tag]
                    candidate = slot.candidate
                    if not candidate or not slot.running() or self.stop_event.is_set():
                        raise RuntimeError('Нет работающего слота для проверки обновления')
                    generation = self.switch_generation
                self.test_core_config(core, slot.config_path)
                switch = self.switch_candidate_blue_green if self.dual_slot_enabled else self.switch_candidate_single_slot
                switch(candidate, 'Xray-core ' + core.version, source='core_update', force_reload=True,
                       trial_core=core, expected_generation=generation)
            self.notify_panel(f'Xray-core обновлён до {core.version}')
        except Exception as exc:
            common.log(f'Xray-core update failed: {exc}', error=True)
            self.notify_panel('Не удалось установить обновление Xray-core. Подробности в журнале.', True)
        finally:
            self.cleanup_after_update()
            with self.lock:
                self.installing_core = False

    def request_core_install(self, version: str) -> None:
        with self.lock:
            release = self.available_core
            if (not common.to_bool(self.options.get('xray_core_updates_enabled', True))
                    or not release or version != release.version):
                raise ValueError('Это обновление Xray-core недоступно')
            if self.installing_core or self.state['jobs']['switch']['running']:
                raise ValueError('Дождитесь завершения текущей операции')
            self.installing_core = True
            threading.Thread(target=self.install_core, args=(release,), daemon=True).start()

    def core_update_loop(self) -> None:
        if not common.to_bool(self.options.get('xray_core_updates_enabled', True)):
            return
        hours = common.bounded_int(self.options.get('xray_core_check_interval_hours', 24),
                                   1, 720, 'xray_core_check_interval_hours')
        while not self.stop_event.is_set():
            try:
                release = latest_release()
                with self.lock:
                    current = banner_version(self.xray_version())
                    if not self.installing_core:
                        self.available_core = release if version_key(release.version) > version_key(current) else None
                        if self.available_core and common.to_bool(self.options.get('xray_core_auto_install', False)):
                            self.request_core_install(release.version)
            except Exception as exc:
                common.log(f'Xray-core update check failed: {exc}', error=True)
            if self.stop_event.wait(hours * 3600):
                return
