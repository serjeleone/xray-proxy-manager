from __future__ import annotations

import copy
import time
from typing import Any
from . import common as xpm_common, errors as xpm_errors


class StatusMixin:
    def notify_panel(self, message: str, error: bool = False) -> None:
        xpm_common.log(message, error=error)
        with self.lock:
            self.panel_events.append({'id': str(time.time_ns()), 'message': message, 'error': error,
                                      'at': xpm_common.now_ts()})

    def health_payload(self) -> dict[str, bool]:
        # Read stable process references without waiting on the manager lock.
        process = self.slots[self.active_slot_tag].process
        running = process is not None and process.poll() is None
        starting = bool(self.state['jobs']['refresh'].get('startup'))
        switching = bool(self.state['jobs']['switch'].get('running'))
        ready = running and self.gateway_running() and bool(self.selector_state.get('available'))
        return {'ok': starting or switching or ready, 'xray_running': running,
                'starting': starting, 'proxy_paused_by_wifi': self.wifi_paused}

    def status_payload(self) -> dict[str, Any]:
        with self.lock:
            if not self.state['jobs']['refresh'].get('startup') and self.rebind_slot_candidates():
                self.save_state()
            active_slot = self.slots[self.active_slot_tag]
            running_slots = {tag: slot for tag, slot in self.slots.items() if slot.running()}
            process_running = self.active_slot_tag in running_slots
            active, selected, mismatch = self.effective_active_candidate()
            runtime_active_candidate = active_slot.candidate or selected or active
            effective_id = runtime_active_candidate.id if runtime_active_candidate else ''
            slot_display_ids: dict[str, str] = {}
            candidates = []
            for item in self.candidates:
                assigned_slots = [
                    tag for tag, slot in running_slots.items()
                    if self.same_candidate_identity(item, slot.candidate)
                    and self.same_outbound(item, slot.candidate)
                ]
                slot_display_ids.update({tag: item.id for tag in assigned_slots})
                draining_slots = [
                    tag for tag in assigned_slots if self.slots[tag].draining
                ]
                is_active = bool(
                    process_running and self.active_slot_tag in assigned_slots
                )
                payload = item.public(self.latencies.get(item.id), is_active)
                payload['slot_tags'] = assigned_slots
                payload['draining_slots'] = draining_slots
                payload['draining'] = bool(draining_slots)
                payload['excluded'] = self.candidate_is_excluded(item)
                payload['checking'] = item.id in getattr(self, 'latency_checking_ids', set())
                payload['suspect'] = not is_active and item.id in self.state.get('suspect_candidate_ids', [])
                payload['config_changed'] = bool(
                    process_running
                    and self.same_candidate_identity(item, active_slot.candidate)
                    and not self.same_outbound(item, active_slot.candidate)
                )
                candidates.append(payload)

            # A running slot may still use an outbound removed or changed by a
            # subscription refresh. Keep that exact runtime snapshot visible;
            # a stable ID alone does not prove the new configuration is running.
            for tag, slot in running_slots.items():
                if tag in slot_display_ids:
                    continue
                stale = slot.candidate
                stale_id = slot.candidate_id or (stale.id if stale else '')
                display_id = self.slot_candidate_id(tag)
                slot_display_ids[tag] = display_id
                latency = self.latencies.get(display_id)
                if latency is None and stale_id:
                    latency = self.latencies.get(stale_id)
                payload = {
                    'id': display_id,
                    'source_index': stale.source_index if stale else -1,
                    'outbound_index': stale.outbound_index if stale else -1,
                    'outbound_tag': (
                        stale.outbound_tag if stale else slot.observed_outbound_tag
                    ),
                    'name': slot.candidate_name or (stale.name if stale else '') or f'Слот {tag}',
                    'protocol': stale.protocol if stale else '',
                    'server': stale.server if stale else '',
                    'port': stale.port if stale else None,
                    'country_code': stale.country_code if stale else '',
                    'fingerprint': stale.fingerprint if stale else '',
                    'latency': latency,
                    'active': bool(process_running and tag == self.active_slot_tag),
                    'slot_tags': [tag],
                    'draining_slots': [tag] if slot.draining else [],
                    'draining': bool(slot.draining),
                    'excluded': False,
                    'checking': display_id in getattr(self, 'latency_checking_ids', set()),
                    'suspect': tag != self.active_slot_tag and stale_id in self.state.get('suspect_candidate_ids', []),
                }
                candidates.append(payload)
            protocols = sorted({item.protocol for item in self.candidates})
            countries = sorted({
                item.country_code for item in self.candidates
                if item.country_code
            })
            available_count = sum(
                1 for item in candidates
                if (item.get('latency') or {}).get('status') == 'ok'
            )
            unavailable_count = sum(
                1 for item in candidates
                if (item.get('latency') or {}).get('status') == 'error'
            )
            slots_payload = {}
            for tag, slot in self.slots.items():
                slots_payload[tag] = {
                    'tag': tag,
                    'running': tag in running_slots,
                    'active': tag == self.active_slot_tag,
                    'draining': slot.draining,
                    'candidate_id': slot.candidate_id,
                    'display_candidate_id': slot_display_ids.get(tag, ''),
                    'candidate_name': slot.candidate_name,
                    'candidate_fingerprint': slot.candidate.fingerprint if slot.candidate else '',
                    'candidate_outbound_tag': slot.candidate.outbound_tag if slot.candidate else '',
                    'candidate_protocol': slot.candidate.protocol if slot.candidate else '',
                    'candidate_server': slot.candidate.server if slot.candidate else '',
                    'candidate_port': slot.candidate.port if slot.candidate else None,
                    'socks_tcp': slot.socks_tcp,
                    'socks_udp': slot.socks_udp,
                    'started_at': slot.started_at,
                    'drain_started_at': slot.drain_started_at,
                    'drain_zero_since': slot.drain_zero_since,
                    'drain_protect_until': slot.drain_protect_until,
                    'drain_connections': slot.drain_connections,
                    'drain_tcp_connections': slot.drain_tcp_connections,
                    'drain_udp_connections': slot.drain_udp_connections,
                    'drain_bytes': slot.drain_bytes,
                    'drain_last_error': slot.drain_last_error,
                    'drain_degraded_checks': slot.drain_degraded_checks,
                    'drain_last_latency_ms': slot.drain_last_latency_ms,
                    'drain_last_checked_at': slot.drain_last_checked_at,
                    'drain_new_connections': slot.drain_new_connections,
                    'drain_stalled_connections': slot.drain_stalled_connections,
                    'observed_outbound_tag': slot.observed_outbound_tag,
                    'observed_outbound_at': slot.observed_outbound_at,
                }
            active_card = next((item for item in candidates if item['active']), None)
            active_latency = active_card['latency'] if active_card else self.latencies.get(effective_id)
            return {
                'version': xpm_common.ADDON_VERSION,
                'commit': xpm_common.ADDON_COMMIT,
                'proxy': self.proxy_status_payload(),
                'wifi': self.wifi_status_payload(),
                'release_notes': xpm_common.release_notes_payload(),
                'xray_version': self.xray_version(),
                'core_update': {
                    'version': self.available_core.version if self.available_core else '',
                    'installing': self.installing_core,
                },
                'events': [event for event in self.panel_events if xpm_common.now_ts() - event['at'] < 30],
                'started_at': self.started_at,
                'switch_history': self.switch_history.payload(),
                'xray_running': process_running,
                'throughput': self.throughput_payload(),
                'active': runtime_active_candidate.public(active_latency, True) if runtime_active_candidate else None,
                'selected_active': selected.public(self.latencies.get(selected.id), selected.id == effective_id) if selected else None,
                'observed_outbound_tag': active_slot.observed_outbound_tag,
                'observed_outbound_at': active_slot.observed_outbound_at,
                'route_mismatch': mismatch,
                'candidates': candidates,
                'protocols': protocols,
                'countries': countries,
                'availability': {
                    'available': available_count,
                    'unavailable': unavailable_count,
                    'untested': max(0, len(candidates) - available_count - unavailable_count),
                    'total': len(candidates),
                },
                'subscription': {
                    'attempt_messages': list(self.state.get('subscription_attempt_messages') or []),
                    'updated_at': self.state.get('subscription_updated_at'),
                    'last_attempt_at': self.state.get('subscription_last_attempt_at'),
                    'last_success_at': self.state.get('subscription_last_success_at') or self.state.get('subscription_updated_at'),
                    'last_error_at': self.state.get('subscription_last_error_at'),
                    'error': xpm_errors.human_subscription_error(self.state['subscription_error'])
                    if self.state.get('subscription_error') else '',
                    'consecutive_failures': int(
                        self.state.get('subscription_consecutive_failures') or 0
                    ),
                    'next_update_at': self.next_update_at,
                    'url': self.subscription_url,
                    'update_interval_hours': self.update_interval_hours,
                },
                'jobs': copy.deepcopy(self.state.get('jobs') or {}),
                'auto_checker': {
                    'enabled': self.auto_checker_enabled,
                    'switch_to_best': self.auto_switch_best_enabled,
                    'switching_preset': self.switching_preset,
                    'preferred_country': getattr(self, 'auto_switch_preferred_country', ''),
                    'preferred_protocol': getattr(self, 'auto_switch_preferred_protocol', ''),
                    'excluded': self.auto_switch_excluded,
                    'excluded_check_strategy': self.excluded_check_strategy,
                    'min_ping_delta_ms': self.auto_switch_min_ping_delta_ms,
                    'interval_seconds': self.auto_check_interval_seconds,
                    'failure_threshold': self.auto_check_failures,
                    'max_latency_ms': self.auto_check_max_latency_ms,
                    'best_check_interval_seconds': self.auto_best_check_interval_seconds,
                    'current_failures': int(self.state.get('auto_check_failures') or 0),
                    'last_check_at': self.state.get('auto_check_last_at'),
                    'last_best_check_at': self.state.get('auto_best_check_last_at'),
                    'last_error': self.state.get('auto_check_last_error') or '',
                    'last_switch_at': self.state.get('last_switch_at'),
                    'last_switch_reason': self.state.get('last_switch_reason') or '',
                    'last_switch_source': self.state.get('last_switch_source') or '',
                },
                'ui_settings': {
                    'port': getattr(self, 'ui_port', xpm_common.DEFAULT_UI_PORT),
                    'sort': self.ui_sort,
                    'protocol_filter': self.ui_protocol_filter,
                    'max_ping_ms': self.ui_max_ping_ms,
                    'hide_unavailable': self.ui_hide_unavailable,
                    'hide_excluded': self.ui_hide_excluded,
                },
                'selector': copy.deepcopy(self.selector_state),
                'blue_green': {
                    'mode': 'dual' if self.dual_slot_enabled else 'single',
                    'dual_slot_enabled': self.dual_slot_enabled,
                    'active_slot': self.active_slot_tag,
                    'selector_tag': self.selector_tag,
                    'drain_quiet_seconds': self.drain_quiet_seconds,
                    'drain_timeout_minutes': self.drain_timeout_minutes,
                    'switching_preset': self.switching_preset,
                    'slots': slots_payload,
                },
                'primary_test_url': self.primary_test_url,
                'secondary_test_url': self.secondary_test_url,
            }
