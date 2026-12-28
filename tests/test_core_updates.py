from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from conftest import DummyProcess
from xpm import core_updates as updates


def package(monkeypatch, version='27.1.2', *, fails=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('xray', f'''#!/bin/sh
if [ "$1" = version ]; then echo "Xray {version} (Xray, test)"; exit 0; fi
if [ "$1" = run ] && [ "$2" = -test ]; then exit {int(fails)}; fi
exec sleep 30
''')
        archive.writestr('../unwanted', b'ignored')
    payload = data.getvalue()
    release = updates.Release(version, 'https://example.test/xray', hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(updates, 'download', lambda url, limit, timeout, output: output.write(payload))
    return release


@pytest.mark.parametrize('arch, name', [('x86_64', '64'), ('aarch64', 'arm64-v8a')])
def test_release_is_stable_official_and_pinned(monkeypatch, arch, name):
    monkeypatch.setattr(updates.platform, 'machine', lambda: arch)
    asset = f'Xray-linux-{name}.zip'
    url = f'{updates.DOWNLOAD}/v27.1.2/{asset}'
    entry = {'name': asset, 'browser_download_url': url, 'digest': 'sha256:' + 'a' * 64}
    data = {'tag_name': 'v27.1.2', 'assets': [entry]}
    monkeypatch.setattr(updates, 'download', lambda *_: json.dumps(data))
    assert updates.latest_release() == updates.Release('27.1.2', url, 'a' * 64)
    for invalid in ({'prerelease': True}, {'draft': True}, {'tag_name': '../x'},
                    {'assets': [dict(entry, digest=None)]},
                    {'assets': [dict(entry, browser_download_url='https://example.test/x')]}):
        monkeypatch.setattr(updates, 'download', lambda *_: json.dumps({**data, **invalid}))
        with pytest.raises(ValueError):
            updates.latest_release()


@pytest.mark.parametrize('enabled, auto, hours, calls', [
    (True, False, 24, []), (True, True, 6, ['26.12.22']), (False, True, 24, []),
])
def test_core_schedule(manager_factory, monkeypatch, enabled, auto, hours, calls):
    instance = manager_factory()
    instance._xray_version_cache = 'Xray 26.9.9 abc'
    if hours != 24 or not enabled:
        instance.options.update(xray_core_updates_enabled=enabled, xray_core_auto_install=auto,
                                xray_core_check_interval_hours=hours)
    monkeypatch.setattr(updates, 'latest_release', lambda: updates.Release('26.12.22', 'url', 'hash'))
    checked = []
    installed = []
    instance.request_core_install = installed.append
    instance.stop_event.wait = lambda seconds: checked.append(seconds) or True
    instance.core_update_loop()
    assert checked == ([hours * 3600] if enabled else [])
    assert bool(instance.available_core) is enabled
    assert installed == calls


def test_reject_stale_duplicate_or_disabled_request(manager_factory):
    instance = manager_factory()
    instance.available_core = updates.Release('27.1.1', 'url', 'hash')
    with pytest.raises(ValueError):
        instance.request_core_install('27.1.2')
    instance.installing_core = True
    with pytest.raises(ValueError):
        instance.request_core_install('27.1.1')
    instance.installing_core = False
    instance.options['xray_core_updates_enabled'] = False
    with pytest.raises(ValueError):
        instance.request_core_install('27.1.1')


@pytest.fixture
def app(m, manager_factory, candidate_factory, isolated_paths, monkeypatch, tmp_path):
    candidate = candidate_factory()
    instance = manager_factory([candidate])
    instance.active_candidate_id = candidate.id
    slot = instance.slots['xray-a']
    slot.config_path.write_text('{}')
    slot.candidate = candidate
    slot.candidate_id = candidate.id
    slot.process = DummyProcess()
    instance.selector_status = lambda: instance.active_slot_tag
    instance.switch_selector = lambda tag: None
    instance.capture_drain_connection_baseline = lambda tag: None
    instance.post_switch_watch = lambda *_: None
    instance.validate_slot = lambda *a, **k: (22, [('test', 22)])
    instance.build_config = lambda *a, **k: {}
    bundled = tmp_path / 'bundled'
    bundled.write_text('#!/bin/sh\nif [ "$1" = version ]; then echo "Xray 26.9.9"; exit; fi\nexec sleep 30\n')
    bundled.chmod(0o700)
    monkeypatch.setattr(m.common, 'XRAY_BIN', str(bundled))
    yield instance
    instance.stop_xray()


@pytest.mark.parametrize('dual', [True, False])
def test_install_reboot_cleanup_and_reject_tampering(app, manager_factory, monkeypatch, dual):
    app.dual_slot_enabled = dual
    folder = app.core_directory()
    (folder / 'notes.txt').write_text('keep')
    for version in ('27.1.2', '27.1.3'):
        release = package(monkeypatch, version)
        app.available_core = release
        app.install_core(release)
        assert app.active_core.version == version
        assert app.available_core is None
        assert app.slots[app.active_slot_tag].running()
        assert app.slots[app.active_slot_tag].core == app.active_core
        assert app.xray_version().startswith(f'Xray {version}')
        assert sorted(path.name for path in folder.iterdir()) == ['current.json', 'notes.txt', f'xray-{version}']
        if dual:
            app.stop_slot(app.other_slot_tag(app.active_slot_tag))
    restarted = manager_factory()
    restarted._xray_version_cache = 'Xray 26.12.22'
    restarted.restore_core()
    assert restarted.active_core.version == version
    binary = folder / f'xray-{version}'
    binary.write_bytes(b'changed')
    for change_hash in (False, True):
        if change_hash:
            record = json.loads(app.core_manifest.read_text())
            record['sha256'] = updates.sha256(binary)
            app.core_manifest.write_text(json.dumps(record))
        restarted = manager_factory()
        restarted._xray_version_cache = 'Xray 26.12.22'
        restarted.restore_core()
        assert restarted.active_core is None


@pytest.mark.parametrize('dual', [True, False])
@pytest.mark.parametrize('failure', ['checksum', 'config', 'probe'])
def test_bad_update_preserves_working_core(app, monkeypatch, dual, failure):
    app.dual_slot_enabled = dual
    app.install_core(package(monkeypatch))
    original = app.active_core
    old_slot = app.active_slot_tag
    if dual:
        app.stop_slot(app.other_slot_tag(old_slot))
    release = package(monkeypatch, '27.1.3', fails=failure == 'config')
    if failure == 'checksum':
        release = updates.Release(release.version, release.url, 'b' * 64)
    if failure == 'probe':
        def validate(tag, enforce_latency_limit=True):
            if enforce_latency_limit:
                raise RuntimeError('failed health check')
        app.validate_slot = validate
    app.install_core(release)
    assert app.active_core == original and original.version == '27.1.2'
    assert app.active_slot_tag == old_slot and app.slots[old_slot].running()
    assert app.slots[old_slot].core == original
    assert app.panel_events[-1]['error']
    assert [f.name for f in app.core_directory().glob('xray-*')] == ['xray-27.1.2']


def test_late_rollback_restores_previous_binary_without_retaining_failed_release(app, monkeypatch):
    app.install_core(package(monkeypatch))
    app.stop_slot('xray-a')
    app.install_core(package(monkeypatch, '27.1.3'))
    assert app.active_core.version == '27.1.3'
    app.stop_slot("xray-a")
    assert app.rollback_after_active_exit('xray-a')
    assert app.active_core.version == '27.1.2'
    assert [p.name for p in app.core_directory().glob('xray-*')] == ['xray-27.1.2']
