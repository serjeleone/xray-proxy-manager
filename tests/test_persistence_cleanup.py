from __future__ import annotations

import json

from conftest import DummyProcess


def test_prune_candidate_cache_preserves_runtime_and_recovery(m, manager_factory, candidate_factory, isolated_paths):
    current = candidate_factory('current')
    instance = manager_factory([current])
    instance.active_candidate_id = 'active'
    instance.slots['xray-a'].candidate_id = 'active'
    instance.slots['xray-a'].process = DummyProcess()
    instance.slots['xray-b'].candidate = candidate_factory('draining')
    instance.slots['xray-b'].candidate_id = 'draining'
    instance.slots['xray-b'].process = DummyProcess()
    instance.slots['xray-b'].draining = True
    m.persistence.atomic_write_json(m.common.LAST_GOOD_META_PATH, {'candidate_id': 'recovery'})
    retained = {'current', 'active', 'draining', 'recovery'}
    old = {f'old-{i}' for i in range(2000)}
    instance.state['candidate_identities'] = {cid: {'key': cid, 'revision': 'rev'} for cid in retained | old}
    instance.latencies = {cid: {'status': 'ok', 'latency_ms': 100} for cid in retained | old | {'slot:xray-b'}}
    instance.candidate_aliases = {'old-alias': 'old-0', 'current-alias': 'current'}
    instance.latency_versions = {cid: 1 for cid in retained | old}
    instance.state['jobs']['latency']['running'] = True

    assert instance.prune_candidate_cache()
    assert set(instance.state['candidate_identities']) == retained
    assert set(instance.latencies) == retained | {'slot:xray-b'}
    assert instance.candidate_aliases == {'current-alias': 'current'}
    assert 'old-0' in instance.latency_versions
    instance.state['jobs']['latency']['running'] = False
    instance.prune_latency_versions()
    assert set(instance.latency_versions) == retained
    assert not instance.prune_candidate_cache()


def test_no_subscription_does_not_prune_recovery_cache(manager_factory):
    instance = manager_factory([])
    instance.state['candidate_identities'] = {'old': {'key': 'key', 'revision': 'rev'}}
    instance.latencies = {'old': {'status': 'ok', 'latency_ms': 100}}
    assert not instance.prune_candidate_cache()
    assert 'old' in instance.state['candidate_identities']
    assert 'old' in instance.latencies


def test_startup_cleanup_only_removes_known_atomic_temporary_files(m, isolated_paths):
    work = m.common.WORKDIR
    stale = [work / '.state.json.a376wfj0', work / '.latencies.json.12345678']
    preserved = [work / 'state.json', work / 'latencies.json', work / '.state.json.backup',
                 work / '.unrelated.json.12345678']
    for path in stale + preserved:
        path.write_text('data', encoding='utf-8')
    m.persistence.cleanup_atomic_temporary_files()
    assert all(not path.exists() for path in stale)
    assert all(path.read_text(encoding='utf-8') == 'data' for path in preserved)


def test_service_json_is_compact_and_round_trips(m, isolated_paths):
    payload = {'ключ': {'latency_ms': 100, 'status': 'ok'}}
    for path in (m.common.STATE_PATH, m.common.LATENCY_PATH):
        m.persistence.atomic_write_json(path, payload)
        assert path.read_text(encoding='utf-8') == json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')
        ) + '\n'
        assert m.persistence.load_json(path, {}) == payload


def test_full_scan_batches_writes_and_flushes_final_results(m, manager_factory, candidate_factory, isolated_paths):
    candidates = [candidate_factory(f'candidate-{i}') for i in range(35)]
    instance = manager_factory(candidates)
    writes = []
    state_writes = []
    instance.save_latencies = lambda: writes.append(len(instance.latencies))
    instance.save_state = lambda: state_writes.append(instance.state['jobs']['latency']['progress'])
    instance.test_candidate_for_full_scan = lambda item: {
        'status': 'ok', 'latency_ms': 100, 'checked_at': 1000, 'error': '',
    }

    instance.latency_job(switch_to_best=False)

    assert len(instance.latencies) == 35
    assert writes[-1] == 35
    assert len(writes) < 35
    assert state_writes[-1] == 35
    assert not instance.state['jobs']['latency']['running']
