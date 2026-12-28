const state = {
  payload: null,
  settingsInitialized: false,
  filterSaveTimer: null,
  restartChanges: null,
  logsOpen: false,
  logsTimer: null,
  logsFetchInFlight: false,
  logsLines: [],
  logsRenderedLines: [],
  logsTotal: 0,
  logsUpdateDeferred: false,
  logsDeferredStickToBottom: false,
  logSearchQuery: '',
  logSearchIndex: -1,
  logWrapDisabled: true,
  savedAutoChecker: null,
  savedSubscription: null,
  protocolsSignature: '',
  preferredCountriesSignature: '',
  preferredCountryDraft: null,
  preferredProtocolsSignature: '',
  preferredProtocolDraft: null,
  statusRefreshDeferred: false,
  changelogOpen: false,
  releaseNotes: [],
  throughputFetchInFlight: false,
  switchInFlight: false,
  modeInFlight: false,
  statusController: null,
};

const $ = (id) => document.getElementById(id);
const api = (path) => new URL(path.replace(/^\//, ''), window.location.href.endsWith('/') ? window.location.href : `${window.location.href}/`).toString();

// Home Assistant owns the authenticated connection and the Ingress cookie.
const ingressFrame = window.parent !== window && location.pathname.startsWith('/api/hassio_ingress/');
const ingressInterrupted = new Error('Запрос не выполнен. Повторите действие.');
let ingressGeneration = 0;
let ingressRecovering = false;
let ingressRetryDelay = 1000;

async function requestIngressSession() {
  const panel = window.frameElement?.getRootNode().host;
  const hass = panel?.hass || window.parent.document.querySelector('home-assistant')?.hass;
  if (!hass) return;
  const path = window.parent.location.pathname;
  const slug = panel?.panel?.config?.addon || path.match(/^\/(?:app\/|hassio\/ingress\/)?([^/]+)/)?.[1];
  let result;
  try {
    result = await hass.callWS({ type: 'supervisor/ingress/session', slug });
  } catch (error) {
    if (error?.code !== 'unknown_command') throw error;
    result = await hass.callWS({ type: 'supervisor/api', endpoint: '/ingress/session', method: 'post' });
  }
  return result?.session;
}

async function renewIngressSession() {
  let timer;
  try {
    const timeout = new Promise((_, reject) => {
      timer = window.setTimeout(() => reject(new Error('Ingress timeout')), 15000);
    });
    const session = await Promise.race([requestIngressSession(), timeout]);
    if (!session) return;
    const secure = location.protocol === 'https:' ? ';Secure' : '';
    document.cookie = `ingress_session=${session};path=/api/hassio_ingress/;SameSite=Strict${secure}`;
  } finally {
    window.clearTimeout(timer);
  }
}

async function recoverIngress() {
  if (document.hidden) return;
  try {
    const readStatus = () => fetch(api('api/status'), {
      cache: 'no-store', signal: AbortSignal.timeout(15000),
    });
    // The host may already have refreshed the cookie while the phone was waking.
    let response = await readStatus();
    if (response.status === 401) {
      await renewIngressSession();
      response = await readStatus();
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    render(payload);
    ingressRecovering = false;
    ingressRetryDelay = 1000;
    fetchThroughput();
    if (state.logsOpen) fetchLogs();
  } catch (_error) {
    window.setTimeout(scheduleIngressRecovery, ingressRetryDelay);
    ingressRetryDelay = Math.min(30000, ingressRetryDelay * 2);
  }
}

let recoveryAttempt = null;
function scheduleIngressRecovery() {
  if (ingressRecovering && !recoveryAttempt && !document.hidden) {
    recoveryAttempt = recoverIngress().finally(() => { recoveryAttempt = null; });
  }
}

async function fetchApi(path, options) {
  if (ingressRecovering) throw ingressInterrupted;
  const generation = ingressGeneration;
  const response = await fetch(api(path), options);
  if (generation !== ingressGeneration) throw ingressInterrupted;
  if (ingressFrame && response.status === 401) {
    ingressGeneration++;
    ingressRecovering = true;
    scheduleIngressRecovery();
    throw ingressInterrupted;
  }
  return response;
}

let hapticMessageId = 1;
let lastHapticAt = 0;

function accessibleContexts() {
  const contexts = [];
  for (const candidate of [window, window.parent, window.top]) {
    try {
      if (candidate && !contexts.includes(candidate)) contexts.push(candidate);
    } catch (_error) { /* cross-origin parent */ }
  }
  return contexts;
}

function postNativeHaptic(context, message) {
  try {
    if (context.externalAppV2?.postMessage) {
      context.externalAppV2.postMessage(message);
      return true;
    }
    if (context.externalApp?.externalBus) {
      context.externalApp.externalBus(message);
      return true;
    }
    if (context.webkit?.messageHandlers?.externalBus?.postMessage) {
      context.webkit.messageHandlers.externalBus.postMessage(message);
      return true;
    }
  } catch (_error) { /* unavailable or protected native bridge */ }
  return false;
}

function dispatchFrontendHaptic(context, hapticType) {
  try {
    context.dispatchEvent(new context.CustomEvent('haptic', {
      bubbles: false,
      composed: false,
      detail: hapticType,
    }));
    return true;
  } catch (_error) {
    return false;
  }
}

function sendHomeAssistantHaptic(hapticType = 'light') {
  const message = JSON.stringify({
    id: hapticMessageId++,
    type: 'haptic',
    payload: { hapticType },
  });
  const contexts = accessibleContexts().reverse();

  for (const context of contexts) {
    if (postNativeHaptic(context, message)) return 'native';
  }
  for (const context of contexts) {
    if (dispatchFrontendHaptic(context, hapticType)) return 'frontend';
  }
  return 'none';
}

function hapticFeedback(hapticType = 'light') {
  const delivery = sendHomeAssistantHaptic(hapticType);
  if (delivery !== 'native' && typeof navigator.vibrate === 'function') {
    try { navigator.vibrate(18); } catch (_error) { /* unsupported browser */ }
  }
}

function hapticOnce(hapticType = 'light') {
  const now = Date.now();
  if (now - lastHapticAt < 90) return;
  lastHapticAt = now;
  hapticFeedback(hapticType);
}

function interactiveControlFromEvent(event) {
  const target = event.target instanceof Element ? event.target : null;
  const control = target?.closest('button, .switch, .check-control');
  if (!control) return null;
  const disabled = control.matches('button:disabled') || Boolean(control.querySelector?.('input:disabled'));
  return disabled ? null : control;
}

document.addEventListener('pointerdown', (event) => {
  if (!interactiveControlFromEvent(event)) return;
  hapticOnce('light');
}, { capture: true, passive: true });

if (!window.PointerEvent) {
  document.addEventListener('touchstart', (event) => {
    if (interactiveControlFromEvent(event)) hapticOnce('light');
  }, { capture: true, passive: true });
}

document.addEventListener('keydown', (event) => {
  if (!['Enter', ' '].includes(event.key)) return;
  if (interactiveControlFromEvent(event)) hapticOnce('light');
}, { capture: true });

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#039;');
}

function formatDateTime(timestamp) {
  if (!timestamp) return 'нет данных';
  return new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'medium' })
    .format(new Date(timestamp * 1000));
}

function formatRelative(timestamp) {
  if (!timestamp) return 'нет данных';
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - timestamp));
  if (seconds < 10) return 'только что';
  if (seconds < 60) return `${seconds} сек. назад`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} мин. назад`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} ч. назад`;
  const days = Math.floor(hours / 24);
  return `${days} дн. назад`;
}

function formatHostPort(host, port) {
  const value = String(host || '').trim();
  const formattedHost = value.includes(':') && !value.startsWith('[') ? `[${value}]` : value;
  return port ? `${formattedHost}:${port}` : formattedHost;
}

function protocolMeta(item) {
  const endpoint = item.server ? `${item.server}${item.port ? `:${item.port}` : ''}` : 'адрес скрыт в конфигурации';
  return [endpoint, item.outbound_tag].filter(Boolean).join(' · ');
}

function latencyRank(item) {
  const latency = item.latency;
  if (latency?.status === 'ok' && Number.isFinite(latency.latency_ms)) return latency.latency_ms;
  return Number.POSITIVE_INFINITY;
}

function candidateRuntimeState(item, payload) {
  const blueGreen = payload.blue_green || {};
  const slots = blueGreen.slots || {};
  // The running slots are the source of truth for both the header and cards.
  // Never infer selection from row flags, fingerprints, latency or list order.
  const slotTags = Object.entries(slots)
    .filter(([tag, slot]) => slot.running
      && (slot.display_candidate_id || slot.candidate_id || `slot:${tag}`) === item.id)
    .map(([tag]) => tag);
  const drainingSlots = slotTags.filter((tag) => slots[tag].draining && tag !== blueGreen.active_slot);
  return {
    active: Boolean(payload.xray_running && slotTags.includes(blueGreen.active_slot)),
    slotTags,
    drainingSlots,
  };
}

function candidatePinPriority(item, payload) {
  const runtime = candidateRuntimeState(item, payload);
  if (runtime.active) return 0;
  if (runtime.drainingSlots.length) return 1;
  if (runtime.slotTags.length) return 2;
  return 3;
}

function currentUiSettings() {
  return {
    sort: $('sortSelect').value,
    protocol_filter: $('protocolFilter').value,
    max_ping_ms: Number.parseInt($('maxPing').value || '0', 10) || 0,
    hide_unavailable: $('hideUnavailable').checked,
    hide_excluded: $('hideExcluded').checked,
  };
}

function normalizeAutoSwitchExclusions(value) {
  const seen = new Set();
  const result = [];
  String(value || '')
    .split(/[,;\n]+/)
    .map((item) => item.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .forEach((item) => {
      const normalized = /^[A-Za-z]{2}$/.test(item) ? item.toUpperCase() : item;
      const key = normalized.toLocaleLowerCase('ru-RU');
      if (seen.has(key)) return;
      seen.add(key);
      result.push(normalized);
    });
  return result.join(', ');
}

function autoCheckerFormValues() {
  return {
    auto_checker_enabled: $('autoCheckerEnabled').checked,
    auto_switch_best_enabled: $('autoSwitchBestEnabled').checked,
    switching_preset: $('switchingPreset').value,
    auto_check_interval_seconds: Number.parseInt($('autoCheckInterval').value, 10),
    auto_check_failures: Number.parseInt($('autoCheckFailures').value, 10),
    auto_check_max_latency_ms: Number.parseInt($('autoCheckMaxLatency').value, 10),
    auto_best_check_interval_seconds: Number.parseInt($('autoBestCheckInterval').value, 10),
    auto_switch_preferred_country: $('autoSwitchPreferredCountry').value,
    auto_switch_preferred_protocol: $('autoSwitchPreferredProtocol').value,
    excluded_check_strategy: $('excludedCheckStrategy').value,
    auto_switch_excluded: normalizeAutoSwitchExclusions($('autoSwitchExcluded').value),
    auto_switch_min_ping_delta_ms: Number.parseInt($('autoSwitchMinPingDelta').value, 10),
  };
}

function countryDisplayName(code) {
  try {
    const name = new Intl.DisplayNames(['ru-RU'], { type: 'region' }).of(code);
    return name || code;
  } catch (_error) {
    return code;
  }
}

function renderPreferredCountries(payload) {
  const select = $('autoSwitchPreferredCountry');
  const checker = payload.auto_checker || {};
  const desired = state.preferredCountryDraft ?? checker.preferred_country ?? select.value ?? '';
  const codes = [...new Set(
    (payload.countries || [])
      .map((item) => String(item || '').toUpperCase())
      .filter((code) => /^[A-Z]{2}$/.test(code))
      .concat(/^[A-Z]{2}$/.test(desired) ? [desired] : [])
  )].sort((left, right) => countryDisplayName(left).localeCompare(
    countryDisplayName(right), 'ru', { sensitivity: 'base' }
  ));

  // Rebuilding a native <select> closes its open menu. Do not touch it while
  // the user is choosing a country, and do not replace identical options.
  if (select.matches(':focus')) return;
  const signature = codes.join('|');
  if (signature !== state.preferredCountriesSignature) {
    select.innerHTML = [
      '<option value="">Без приоритета</option>',
      ...codes.map((code) => `<option value="${escapeHtml(code)}">${escapeHtml(code)} — ${escapeHtml(countryDisplayName(code))}</option>`),
    ].join('');
    state.preferredCountriesSignature = signature;
  }
  select.value = codes.includes(desired) ? desired : '';
}

function renderPreferredProtocols(payload) {
  const select = $('autoSwitchPreferredProtocol');
  const checker = payload.auto_checker || {};
  const desired = state.preferredProtocolDraft ?? checker.preferred_protocol ?? select.value ?? '';
  const protocols = [...new Set(
    ['VLESS']
      .concat(payload.protocols || [])
      .concat(desired ? [desired] : [])
      .map((value) => String(value || '').trim().toUpperCase())
      .filter(Boolean)
  )].sort((left, right) => left.localeCompare(right, 'ru', { sensitivity: 'base' }));

  if (select.matches(':focus')) return;
  const signature = protocols.join('|');
  if (signature !== state.preferredProtocolsSignature) {
    select.innerHTML = [
      '<option value="">Без приоритета</option>',
      ...protocols.map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`),
    ].join('');
    state.preferredProtocolsSignature = signature;
  }
  select.value = protocols.includes(desired) ? desired : '';
}

function subscriptionFormValues() {
  return {
    subscription_url: $('subscriptionUrl').value.trim(),
    update_interval_hours: Number.parseFloat($('subscriptionInterval').value),
  };
}

function sameSettings(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}

function updateSaveButtons() {
  const autoDirty = state.savedAutoChecker && !sameSettings(autoCheckerFormValues(), state.savedAutoChecker);
  const subscriptionDirty = state.savedSubscription && !sameSettings(subscriptionFormValues(), state.savedSubscription);
  $('saveAutoChecker').classList.toggle('dirty', Boolean(autoDirty));
  $('saveSubscription').classList.toggle('dirty', Boolean(subscriptionDirty));
}

function sortedAndFilteredCandidates(items, payload) {
  const settings = currentUiSettings();
  const protocol = settings.protocol_filter;
  const maxPing = settings.max_ping_ms;
  const filtered = items.filter((item) => {
    // Runtime slots always remain visible, even when their outbound is now
    // excluded, unavailable, outside the filter, or absent from the subscription.
    if (candidatePinPriority(item, payload) < 3) return true;
    if (settings.hide_excluded && item.excluded) return false;
    if (protocol !== 'all' && item.protocol !== protocol) return false;
    if (settings.hide_unavailable && item.latency?.status === 'error') return false;
    if (maxPing > 0 && item.latency?.status === 'ok' && item.latency.latency_ms > maxPing) return false;
    return true;
  });

  const [field, direction] = settings.sort.split('-');
  const factor = direction === 'desc' ? -1 : 1;
  filtered.sort((a, b) => {
    const pinDifference = candidatePinPriority(a, payload) - candidatePinPriority(b, payload);
    if (pinDifference !== 0) return pinDifference;
    const group = (item) => item.latency?.status === 'ok'
      ? (item.suspect ? 1 : 0) : (item.latency?.status === 'error' ? 3 : 2);
    const groupDifference = group(a) - group(b);
    if (groupDifference !== 0) return groupDifference;
    if (field === 'ping') {
      const av = latencyRank(a); const bv = latencyRank(b);
      const aMissing = !Number.isFinite(av); const bMissing = !Number.isFinite(bv);
      if (aMissing !== bMissing) return aMissing ? 1 : -1;
      if (!aMissing && av !== bv) return (av - bv) * factor;
    }
    if (field === 'protocol') {
      const protocolCompare = a.protocol.localeCompare(b.protocol, 'ru', { sensitivity: 'base' });
      if (protocolCompare !== 0) return protocolCompare * factor;
    }
    return a.name.localeCompare(b.name, 'ru', { sensitivity: 'base' }) * factor;
  });
  return filtered;
}

function pingMarkup(item, payload) {
  if (item.checking) return '<span class="ping checking">проверяется…</span>';
  const latency = item.latency;
  if (!latency) return '<span class="ping">не проверен</span>';
  if (latency.status === 'ok') {
    const suspect = item.suspect && !candidateRuntimeState(item, payload).active;
    const hint = suspect ? 'Ранее отключён вручную · ' : '';
    return `<span class="ping ${suspect ? 'suspect' : 'ok'}" title="${escapeHtml(hint + formatDateTime(latency.checked_at))}">${latency.latency_ms} мс</span>`;
  }
  return `<span class="ping bad" title="${escapeHtml(latency.error || 'Ошибка')}">недоступен</span>`;
}

function renderProtocols(protocols) {
  const select = $('protocolFilter');
  const current = select.value || 'all';
  const values = ['all', ...[...new Set(protocols || [])]];
  if (select.matches(':focus')) return;
  const signature = values.join('|');
  if (signature !== state.protocolsSignature) {
    select.innerHTML = values.map((value) => (
      `<option value="${escapeHtml(value)}">${value === 'all' ? 'Все протоколы' : escapeHtml(value)}</option>`
    )).join('');
    state.protocolsSignature = signature;
  }
  select.value = values.includes(current) ? current : 'all';
}

function renderCandidates(payload) {
  const allItems = payload.candidates || [];
  const items = sortedAndFilteredCandidates(allItems, payload);
  const availability = payload.availability || {};
  const total = allItems.length;
  const untested = availability.untested || 0;
  const hiddenByFilters = Math.max(0, total - items.length);
  $('outboundHeading').textContent = `Доступные outbound (доступно ${availability.available || 0}, недоступно ${availability.unavailable || 0}${untested ? `, не проверено ${untested}` : ''})`;
  $('candidateCount').textContent = `Показано ${items.length} из ${total}` +
    (hiddenByFilters ? ` · скрыто фильтрами ${hiddenByFilters}` : '');

  const switching = Boolean(
    payload.jobs?.refresh?.startup || payload.jobs?.switch?.running || state.switchInFlight || state.modeInFlight
  );
  const activeIndex = items.findIndex((item) => candidateRuntimeState(item, payload).active);
  const next = items[activeIndex + 1];
  const badge = $('throughputBadge');
  badge.dataset.nextId = next?.id || '';
  badge.disabled = !next || switching;

  if (!items.length) {
    $('outboundList').innerHTML = '<div class="empty">Ни один outbound не соответствует выбранным фильтрам.</div>';
    return;
  }

  const operationRunning = Boolean(
    payload.jobs?.latency?.running || payload.jobs?.refresh?.running || payload.jobs?.switch?.running
  );
  $('outboundList').innerHTML = items.map((item) => {
    const runtime = candidateRuntimeState(item, payload);
    const slotTags = runtime.slotTags;
    const drainingSlots = runtime.drainingSlots;
    const slotBadges = slotTags.map((tag) => (
      `<span class="slot-badge" title="Слот ${escapeHtml(tag)}">${tag === 'xray-a' ? 'A' : 'B'}</span>`
    )).join('');
    const drainingSlot = drainingSlots[0] || '';
    const protocolChip = item.protocol
      ? `<span class="protocol-chip">${escapeHtml(item.protocol)}</span>`
      : '';
    return `
    <article class="outbound-card ${runtime.active ? 'active' : ''} ${drainingSlot ? 'draining' : ''} ${item.latency?.status === 'error' && !item.checking ? 'unavailable' : ''}">
      <div class="outbound-main">
        <div class="outbound-title-row">
          ${slotBadges}
          <span class="outbound-title" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
          ${protocolChip}
          ${runtime.active ? '<span class="active-chip">АКТИВЕН</span>' : ''}
          ${drainingSlot ? '<span class="draining-chip">ЗАВЕРШАЕТ СОЕДИНЕНИЯ</span>' : ''}
        </div>
        <div class="outbound-meta" title="${escapeHtml(protocolMeta(item))}">${escapeHtml(protocolMeta(item))}</div>
      </div>
      <div class="outbound-actions">
        ${drainingSlot ? `<button class="mini-button danger" data-stop-slot="${escapeHtml(drainingSlot)}">Стоп</button>` : ''}
        ${pingMarkup(item, payload)}
        <button class="mini-button" data-test="${escapeHtml(item.id)}" ${operationRunning ? 'disabled' : ''}>Тест</button>
        <button class="mini-button select" data-select="${escapeHtml(item.id)}" ${(runtime.active && !item.config_changed) || switching ? 'disabled' : ''}>${item.config_changed ? 'Применить' : 'Выбрать'}</button>
      </div>
    </article>`;
  }).join('');

  document.querySelectorAll('[data-select]').forEach((button) => {
    button.addEventListener('click', () => selectCandidate(button.dataset.select));
  });
  document.querySelectorAll('[data-test]').forEach((button) => {
    button.addEventListener('click', () => testCandidates(button.dataset.test));
  });
  document.querySelectorAll('.outbound-card [data-stop-slot]').forEach((button) => {
    button.addEventListener('click', () => stopDrainingSlot(button.dataset.stopSlot));
  });
}

function renderTraffic(payload) {
  const button = $('trafficButton');
  const router = payload.router || {};
  const hint = $('trafficHint');
  button.className = 'traffic-button';
  button.disabled = true;
  hint.className = 'traffic-hint';
  $('routerSetup').classList.add('hidden');

  if (!payload.xray_running) {
    button.classList.add('error');
    $('statusDot').className = 'status-dot bad';
    hint.textContent = 'Внешнее правило нельзя включить, пока активный слот не работает';
    hint.classList.add('bad');
    return;
  }

  $('statusDot').className = 'status-dot ok';
  if (!router.configured) {
    button.classList.add('unknown');
    hint.textContent = 'Управление внешним правилом отключено в настройках приложения';
    hint.classList.add('warn');
    return;
  }
  if (!router.available || typeof router.rule_enabled !== 'boolean') {
    button.classList.add('unknown');
    $('statusDot').className = 'status-dot warn';
    hint.textContent = router.error || 'Состояние внешнего правила неизвестно';
    hint.classList.add('warn');
    if (router.public_key) {
      $('routerKeyName').textContent = router.key_name || 'SSH-ключ';
      $('routerPublicKey').textContent = router.public_key;
      $('routerSetup').classList.remove('hidden');
    }
    return;
  }

  const ruleName = router.rule_name || router.rule_section || 'настроенное правило';
  button.disabled = Boolean(router.busy);
  if (router.rule_enabled) {
    button.classList.add('enabled');
    button.title = `Отключить правило ${ruleName}`;
    hint.textContent = `Правило ${ruleName} включено · Для приостановки нажмите кнопку выше.`;
  } else {
    button.classList.add('paused');
    button.title = `Включить правило ${ruleName}`;
    $('statusDot').className = 'status-dot warn';
    hint.textContent = `Правило ${ruleName} приостановлено · Для возобновления нажмите кнопку выше.`;
    hint.classList.add('warn');
  }
}

function renderRuntimeStatus(payload, drainingSlot) {
  const selector = payload.selector || {};
  const reported = payload.xray_running && selector.configured && selector.available;
  const status = payload.xray_running ? 'Xray работает' : 'Xray остановлен';
  $('xrayState').textContent = reported
    ? `${status} · Текущий активный селектор: [${selector.current || '—'}]`
    : status;

  let warning = '';
  if (payload.xray_running) {
    if (!selector.configured) {
      warning = 'Управление селектором отключено. Автоматическое переключение слотов недоступно.';
    } else if (!selector.available) {
      warning = selector.error || 'Selector API недоступен';
    } else if (!selector.connections_supported) {
      warning = `${selector.error || 'Учёт соединений недоступен'}. Автоматическое завершение старого слота приостановлено.`;
    }
  }
  $('selectorWarning').textContent = warning;
  $('selectorWarning').classList.toggle('hidden', !warning);
  if (warning) $('statusDot').className = 'status-dot warn';

  const count = reported && selector.connections_supported ? drainingSlot?.drain_connections : null;
  $('selectorHint').textContent = drainingSlot
    ? `Осталось соединений [${drainingSlot.tag}]: ${count ?? '—'}`
    : '';
}

function initializeSettings(payload) {
  if (state.settingsInitialized) return;
  const checker = payload.auto_checker || {};
  const subscription = payload.subscription || {};
  const ui = payload.ui_settings || {};
  $('autoCheckerEnabled').checked = Boolean(checker.enabled);
  $('autoSwitchBestEnabled').checked = Boolean(checker.switch_to_best);
  $('switchingPreset').value = checker.switching_preset || 'smooth';
  $('autoCheckInterval').value = checker.interval_seconds ?? 60;
  $('autoCheckFailures').value = checker.failure_threshold ?? 3;
  $('autoCheckMaxLatency').value = checker.max_latency_ms ?? 500;
  $('autoBestCheckInterval').value = checker.best_check_interval_seconds ?? 600;
  renderPreferredCountries(payload);
  $('autoSwitchPreferredCountry').value = checker.preferred_country || '';
  state.preferredCountryDraft = null;
  renderPreferredProtocols(payload);
  $('autoSwitchPreferredProtocol').value = checker.preferred_protocol || '';
  state.preferredProtocolDraft = null;
  $('excludedCheckStrategy').value = checker.excluded_check_strategy || 'low';
  $('autoSwitchExcluded').value = checker.excluded ?? 'RU';
  $('autoSwitchMinPingDelta').value = checker.min_ping_delta_ms ?? 100;
  $('subscriptionUrl').value = subscription.url || '';
  $('subscriptionInterval').value = subscription.update_interval_hours ?? 1;
  $('sortSelect').value = ui.sort || 'ping-asc';
  $('maxPing').value = ui.max_ping_ms ?? 1000;
  $('hideUnavailable').checked = Boolean(ui.hide_unavailable);
  $('hideExcluded').checked = ui.hide_excluded !== false;
  renderProtocols(payload.protocols || []);
  $('protocolFilter').value = ui.protocol_filter || 'all';
  state.savedAutoChecker = autoCheckerFormValues();
  state.savedSubscription = subscriptionFormValues();
  updateSaveButtons();
  state.settingsInitialized = true;
}

function renderStartup(job) {
  const starting = Boolean(job?.startup);
  $('heroCard').classList.toggle('starting', starting);
  $('switchHistoryToggle').disabled = starting;
  if (!starting) return;
  $('startupTitle').textContent = `${job.message} · ${job.stage} из 4`;
  $('startupDetail').textContent = job.detail || '';
}

let lastEventId = '';
const panelQueue = [];
function showPanelEvent() {
  const event = panelQueue.shift();
  if (!event) return;
  toast(event.message, event.error);
  showPanelEvent.timer = window.setTimeout(() => {
    showPanelEvent.timer = null;
    showPanelEvent();
  }, 3000);
}

function renderCoreUpdate(payload) {
  const badge = $('coreUpdateBadge');
  const { version, installing } = payload.core_update || {};
  badge.hidden = !version;
  badge.closest('.hero-primary-row').classList.toggle('has-core-update', Boolean(version));
  if (version) {
    badge.disabled = Boolean(installing || payload.jobs?.switch?.running || payload.jobs?.refresh?.startup);
    badge.setAttribute('aria-busy', String(Boolean(installing)));
    badge.title = (installing ? 'Установка' : 'Установить') + ' Xray-core ' + version;
    badge.setAttribute('aria-label', badge.title);
    $('coreUpdateVersion').textContent = ' ' + version;
  }
  for (const event of payload.events || []) {
    if (event.id <= lastEventId) continue;
    lastEventId = event.id;
    panelQueue.push(event);
  }
  if (!showPanelEvent.timer) showPanelEvent();
}

async function installCore() {
  const version = state.payload?.core_update?.version;
  if (!version || $('coreUpdateBadge').disabled) return;
  const warning = state.payload.blue_green?.dual_slot_enabled
    ? 'Новое ядро будет проверено в резервном слоте.'
    : 'В однослотовом режиме текущие соединения прервутся.';
  if (!window.confirm(`Установить Xray-core ${version}?\n${warning}`)) return;
  $('coreUpdateBadge').disabled = true;
  try {
    await post('api/core/install', { version });
    toast(`Установка Xray-core ${version}…`);
  } catch (error) {
    toast(error.message, true);
  } finally {
    await fetchStatus(true);
  }
}

function render(payload) {
  state.payload = payload;
  if (payload.throughput) renderThroughput(payload.throughput);
  renderStartup(payload.jobs?.refresh);
  renderCoreUpdate(payload);
  initializeSettings(payload);
  renderProtocols(payload.protocols || []);
  renderPreferredCountries(payload);
  renderPreferredProtocols(payload);
  const backendProtocol = payload.ui_settings?.protocol_filter || 'all';
  if (!$('protocolFilter').matches(':focus')) $('protocolFilter').value = backendProtocol;

  renderTraffic(payload);
  const active = payload.xray_running ? payload.active : null;
  const switchJob = payload.jobs?.switch || {};
  if (!state.switchInFlight) {
    const targetName = switchJob.running && switchJob.target_name;
    $('activeName').textContent = targetName || active?.name || 'Активный outbound не определён';
    $('activeName').classList.toggle('switching', Boolean(switchJob.running));
  }
  const blueGreen = payload.blue_green || {};
  const activeSlot = blueGreen.slots?.[blueGreen.active_slot];
  const haHost = payload.home_assistant_host || 'host';
  const inboundEndpoint = activeSlot
    ? `${formatHostPort(haHost, activeSlot.socks_tcp)} (SOCKS)`
    : 'SOCKS не запущен';
  const outboundEndpoint = active?.server
    ? `${formatHostPort(active.server, active.port)} (${String(active.protocol || '—').toUpperCase()})`
    : 'Outbound не определён';
  const activeMeta = `${inboundEndpoint} · ${outboundEndpoint}`;
  const drainingSlot = Object.values(blueGreen.slots || {}).find((slot) => slot.draining);
  renderRuntimeStatus(payload, drainingSlot);
  $('activeMeta').textContent = activeMeta;
  const topStop = $('stopDrainTopButton');
  if (drainingSlot) {
    topStop.textContent = `Стоп - ${drainingSlot.tag === 'xray-a' ? 'A' : 'B'}`;
    topStop.dataset.stopSlot = drainingSlot.tag;
    topStop.classList.remove('hidden');
  } else {
    topStop.dataset.stopSlot = '';
    topStop.classList.add('hidden');
  }
  const checker = payload.auto_checker || {};
  $('autoCheckerState').textContent = checker.enabled ? 'Включён' : 'Выключен';
  const slotLastCheck = formatRelative(checker.last_check_at);
  const fullLastCheck = formatRelative(checker.last_best_check_at);
  const lastChecks = `Последняя проверка: ${slotLastCheck}/${fullLastCheck}`;
  const presetLabels = { smooth: 'плавное', adaptive: 'адаптивное', forced: 'принудительное' };
  const presetLabel = presetLabels[checker.switching_preset] || presetLabels.smooth;
  const bestMode = checker.switch_to_best
    ? ` · автопереключение включено · пресет: ${presetLabel} · разница от ${checker.min_ping_delta_ms} мс · предпочитаемая страна: ${checker.preferred_country || 'нет'} · предпочитаемый протокол: ${checker.preferred_protocol || 'нет'} · исключения: ${checker.excluded || 'нет'}`
    : ' · автопереключение выключено';
  const checkerMode = checker.enabled ? '' : ' · авто-чекер выключен';
  const lastError = checker.last_error ? ` · последняя ошибка: ${checker.last_error}` : '';
  $('autoCheckerMeta').textContent = `${checker.interval_seconds}/${checker.best_check_interval_seconds} сек. · порог ${checker.failure_threshold} · ошибок ${checker.current_failures}${checkerMode}${bestMode}. ${lastChecks}${lastError}`;

  const subscription = payload.subscription || {};
  const attemptMessages = subscription.attempt_messages || [];
  $('subscriptionAttemptLog').textContent = attemptMessages.join('\n');
  $('subscriptionAttemptLog').classList.toggle('hidden', attemptMessages.length === 0);
  const subscriptionFailed = Boolean(subscription.error);
  $('subscriptionState').classList.toggle('error-state', subscriptionFailed);
  $('subscriptionMeta').classList.toggle('error-state', subscriptionFailed);
  $('refreshButton').classList.toggle('subscription-error', subscriptionFailed);
  if (subscriptionFailed) {
    $('subscriptionState').textContent = 'Ошибка синхронизации';
    $('subscriptionMeta').textContent = `${subscription.error} · ${formatRelative(subscription.last_error_at || subscription.last_attempt_at)}`;
  } else if (subscription.last_success_at) {
    $('subscriptionState').textContent = 'Синхронизирована';
    $('subscriptionMeta').textContent = `Подписка успешно обновлена ${formatRelative(subscription.last_success_at)}`;
  } else {
    $('subscriptionState').textContent = 'Нет данных';
    $('subscriptionMeta').textContent = 'Успешная синхронизация ещё не выполнялась';
  }

  $('versionBadge').textContent = `v${payload.version}`;
  state.releaseNotes = Array.isArray(payload.release_notes?.items) ? payload.release_notes.items.map(String) : [];
  $('changelogTitle').textContent = `Версия ${payload.release_notes?.version || payload.version}`;
  const changelogList = $('changelogList');
  changelogList.replaceChildren(...(state.releaseNotes.length ? state.releaseNotes : ['Изменения для этой версии не указаны.']).map((item) => {
    const li = document.createElement('li');
    li.innerHTML = escapeHtml(item).replace(/`([^`]+)`/g, '<code>$1</code>');
    return li;
  }));
  $('versionLine').textContent = `Xray Proxy Manager ${payload.version}${payload.commit ? ` ${payload.commit}` : ''} · ${payload.xray_version}`;
  $('syncNote').textContent = subscription.next_update_at
    ? `Следующее обновление: ${formatDateTime(subscription.next_update_at)}`
    : 'Автообновление подписки выключено';

  const latencyJob = payload.jobs?.latency || {};
  const refreshJob = payload.jobs?.refresh || {};
  const running = Boolean(latencyJob.running || refreshJob.running || switchJob.running);
  $('testAllButton').disabled = running;
  $('refreshButton').disabled = running;
  $('slotModeButton').disabled = Boolean(refreshJob.startup || switchJob.running || state.switchInFlight || state.modeInFlight);
  $('slotModeButton').textContent = blueGreen.dual_slot_enabled ? 'Режим: 2 слота' : 'Режим: 1 слот';
  if (running) {
    $('jobBanner').classList.remove('hidden');
    $('jobBanner').textContent = switchJob.running
      ? switchJob.message
      : (latencyJob.running
        ? `${latencyJob.message} (${latencyJob.progress}/${latencyJob.total})`
        : refreshJob.message);
  } else {
    $('jobBanner').classList.add('hidden');
  }
  renderCandidates(payload);
  renderSwitchHistory();
}

const switchChart = { open: false, progress: 0, frame: 0, origin: null, geometry: null };

function paintSwitchReveal() {
  const graph = $('switchHistory');
  const text = $('heroInfoText');
  const stage = $('heroInfoStage');
  const { progress, origin } = switchChart;
  graph.style.visibility = progress > 0 ? 'visible' : 'hidden';
  text.style.visibility = progress < 1 ? 'visible' : 'hidden';
  if (!origin || progress === 0 || progress === 1) {
    graph.style.maskImage = text.style.maskImage = 'none';
    graph.style.webkitMaskImage = text.style.webkitMaskImage = 'none';
    return;
  }
  const width = stage.clientWidth;
  const height = stage.clientHeight;
  const x = origin.x * width;
  const y = origin.y;
  const feather = 10;
  const radius = progress * (Math.max(...[0, width].flatMap((cx) =>
    [0, height].map((cy) => Math.hypot(cx - x, cy - y)))) + feather);
  const inner = Math.max(0, radius - feather / 2);
  const outer = Math.max(0, radius + feather / 2);
  // Exact inverse alpha: the underlying text disappears with the same front.
  graph.style.maskImage = graph.style.webkitMaskImage =
    `radial-gradient(circle at ${x}px ${y}px, #000 ${inner}px, transparent ${outer}px)`;
  text.style.maskImage = text.style.webkitMaskImage =
    `radial-gradient(circle at ${x}px ${y}px, transparent ${inner}px, #000 ${outer}px)`;
  // The normal text can be shorter than the stage on desktop. Use the same
  // coordinate space for both masks without changing its layout.
  text.style.maskSize = text.style.webkitMaskSize = `${width}px ${height}px`;
  text.style.maskRepeat = text.style.webkitMaskRepeat = 'no-repeat';
}

function toggleSwitchHistory(event) {
  const stage = $('heroInfoStage').getBoundingClientRect();
  const button = $('switchHistoryToggle').getBoundingClientRect();
  // Reversing in flight keeps the existing origin and radius continuous.
  if (!switchChart.frame || !switchChart.origin) {
    const pointer = event?.detail > 0;
    switchChart.origin = {
      x: ((pointer ? event.clientX : button.left + button.width / 2) - stage.left) / stage.width,
      y: (pointer ? event.clientY : button.top + button.height / 2) - stage.top,
    };
  }
  switchChart.open = !switchChart.open;
  $('switchHistoryToggle').setAttribute('aria-expanded', String(switchChart.open));
  $('switchHistoryToggle').title = switchChart.open ? 'Скрыть график переключений' : 'Показать график переключений за 12 часов';
  $('switchHistory').setAttribute('aria-hidden', String(!switchChart.open));
  $('heroInfoText').inert = switchChart.open;
  $('heroInfoText').setAttribute('aria-hidden', String(switchChart.open));
  $('switchHistoryTooltip').hidden = true;
  renderSwitchHistory();
  cancelAnimationFrame(switchChart.frame);
  const from = switchChart.progress;
  const target = switchChart.open ? 1 : 0;
  const start = performance.now();
  const duration = (switchChart.open ? 650 : 540) * Math.abs(target - from);
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const step = (now) => {
    const t = reduced || duration === 0 ? 1 : Math.min(1, (now - start) / duration);
    // Fast expanding wave with a soft finish, like a screen unlock.
    const eased = 1 - Math.pow(1 - t, 3);
    switchChart.progress = from + (target - from) * eased;
    paintSwitchReveal();
    switchChart.frame = t < 1 ? requestAnimationFrame(step) : 0;
  };
  switchChart.frame = requestAnimationFrame(step);
}

function renderSwitchHistory() {
  const svg = $('switchHistoryChart');
  const history = state.payload?.switch_history;
  const width = svg.clientWidth;
  const height = svg.clientHeight;
  if (!width || !height) return;
  const statusHeight = $('heroInfoText').querySelector('.status-line').getBoundingClientRect().height;
  $('heroInfoStage').style.setProperty('--switch-status-height', `${statusHeight}px`);
  const ns = 'http://www.w3.org/2000/svg';
  const make = (name, attrs = {}, text) => {
    const node = document.createElementNS(ns, name);
    Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, String(value)));
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const buckets = Array.isArray(history?.buckets) ? history.buckets : [];
  const peak = Math.max(0, ...buckets.map((bucket) => bucket.count));
  const step = Math.max(1, Math.ceil(peak / 3));
  const max = Math.max(3, step * 3);
  const left = Math.max(19, String(max).length * 7 + 8);
  const right = width - 5;
  const top = 7;
  const bottom = Math.max(top + 8, height - 20);
  const x = (ts) => left + (ts - history.start) / (history.end - history.start) * (right - left);
  const y = (count) => bottom - count / max * (bottom - top);
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('aria-label', history
    ? `Переключений за последние 12 часов: ${history.total}. Интервал — 30 минут.`
    : 'Статистика переключений недоступна');
  svg.replaceChildren();
  for (let i = 0; i <= 3; i++) {
    const count = i * step;
    const cy = y(count);
    svg.append(make('line', { x1: left, x2: right, y1: cy, y2: cy, class: i ? 'chart-grid' : 'chart-axis' }),
      make('text', { x: left - 7, y: cy, 'text-anchor': 'end', 'dominant-baseline': 'middle' }, count));
  }
  const labels = ['12ч назад', '9ч', '6ч', '3ч', 'сейчас'];
  labels.forEach((label, i) => {
    const cx = left + (right - left) * i / 4;
    svg.append(make('line', { x1: cx, x2: cx, y1: top, y2: bottom, class: 'chart-grid' }));
    const tick = make('text', { x: i === 0 ? 0 : (i === 4 ? width : cx), y: height - 4,
      'text-anchor': i === 0 ? 'start' : (i === 4 ? 'end' : 'middle') }, label);
    if (history) tick.append(make('title', {}, formatDateTime(history.start + i * 10800)));
    svg.append(tick);
  });
  if (!history || !buckets.length) {
    svg.append(make('text', { x: width / 2, y: (top + bottom) / 2, 'text-anchor': 'middle' },
      'Статистика недоступна'));
    switchChart.geometry = null;
    return;
  }
  const points = buckets.map((bucket, i) => ({
    x: x(i === 0 ? history.start : (i === buckets.length - 1 ? history.end : (bucket.start + bucket.end) / 2)),
    y: y(bucket.count), count: bucket.count,
  }));
  // Straight segments preserve the exact counts: no spline overshoot below 0
  // or smoothing that would hide a switch in the still-open current bucket.
  const line = points.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(' ');
  svg.append(make('path', { d: `${line} L${right},${bottom} L${left},${bottom} Z`, fill: 'var(--spotify)', 'fill-opacity': .6 }),
    make('path', { d: line, class: 'chart-line' }));
  switchChart.geometry = { left, right, history };
}

function switchBucketLabel(bucket) {
  const clock = (ts) => new Date(ts * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  return `${clock(bucket.start)}–${clock(bucket.end)} · переключений: ${bucket.count}`;
}

function inspectSwitchHistory(event) {
  const geometry = switchChart.geometry;
  if (!geometry || !switchChart.open || switchChart.frame) return;
  const rect = $('switchHistoryChart').getBoundingClientRect();
  const fraction = Math.max(0, Math.min(1, (event.clientX - rect.left - geometry.left) / (geometry.right - geometry.left)));
  const timestamp = geometry.history.start + fraction * (geometry.history.end - geometry.history.start);
  const bucket = geometry.history.buckets.find((item) => timestamp < item.end) || geometry.history.buckets.at(-1);
  $('switchHistoryTooltip').textContent = switchBucketLabel(bucket);
  $('switchHistoryTooltip').hidden = false;
}


function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function setLogSearchControls(matchCount) {
  const hasMatches = matchCount > 0;
  $('logsSearchPrevious').disabled = !hasMatches;
  $('logsSearchNext').disabled = !hasMatches;
  $('logsSearchCount').textContent = hasMatches
    ? `${state.logSearchIndex + 1} / ${matchCount}`
    : '0 / 0';
}

function sameLogLines(left, right) {
  return left.length === right.length && left.every((line, index) => line === right[index]);
}

function logSelectionActive() {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return false;
  const content = $('logsContent');
  const nodeInside = (node) => {
    if (!node) return false;
    const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    return node === content || Boolean(element && content.contains(element));
  };
  return nodeInside(selection.anchorNode) || nodeInside(selection.focusNode);
}

function renderLogs({ scrollToMatch = false, queryChanged = false } = {}) {
  const content = $('logsContent');
  const query = $('logsSearchInput').value.trim();
  const plainText = state.logsLines.length ? state.logsLines.join('\n') : 'Логи пока пусты.';

  if (!query) {
    state.logSearchQuery = '';
    state.logSearchIndex = -1;
    content.textContent = plainText;
    state.logsRenderedLines = [...state.logsLines];
    setLogSearchControls(0);
    return;
  }

  const expression = new RegExp(escapeRegExp(query), 'gi');
  let matchNumber = 0;
  const renderedLines = state.logsLines.map((line) => {
    let cursor = 0;
    let rendered = '';
    expression.lastIndex = 0;
    for (const match of line.matchAll(expression)) {
      const start = match.index ?? 0;
      const value = match[0];
      rendered += escapeHtml(line.slice(cursor, start));
      rendered += `<mark class="log-search-match" data-log-match="${matchNumber}">${escapeHtml(value)}</mark>`;
      matchNumber += 1;
      cursor = start + value.length;
      if (!value.length) expression.lastIndex += 1;
    }
    rendered += escapeHtml(line.slice(cursor));
    return rendered;
  });

  state.logSearchQuery = query;
  state.logsRenderedLines = [...state.logsLines];
  if (matchNumber === 0) {
    state.logSearchIndex = -1;
    content.innerHTML = renderedLines.length ? renderedLines.join('\n') : escapeHtml(plainText);
    setLogSearchControls(0);
    return;
  }

  if (queryChanged || state.logSearchIndex < 0) state.logSearchIndex = 0;
  state.logSearchIndex = Math.min(state.logSearchIndex, matchNumber - 1);
  content.innerHTML = renderedLines.join('\n');

  const matches = [...content.querySelectorAll('.log-search-match')];
  const selected = matches[state.logSearchIndex];
  selected?.classList.add('current');
  setLogSearchControls(matchNumber);
  if (scrollToMatch) selected?.scrollIntoView({ block: 'center', behavior: 'smooth' });
}

function commitLogRender({ forceFull = false, stickToBottom = false } = {}) {
  if (logSelectionActive()) {
    state.logsUpdateDeferred = true;
    state.logsDeferredStickToBottom = state.logsDeferredStickToBottom || stickToBottom;
    return false;
  }

  const content = $('logsContent');
  const query = $('logsSearchInput').value.trim();
  const prefixMatches = state.logsRenderedLines.length > 0
    && state.logsRenderedLines.length <= state.logsLines.length
    && state.logsRenderedLines.every((line, index) => line === state.logsLines[index]);

  if (!forceFull && !query && prefixMatches) {
    const suffix = state.logsLines.slice(state.logsRenderedLines.length);
    if (suffix.length) {
      content.append(document.createTextNode(`\n${suffix.join('\n')}`));
      state.logsRenderedLines = [...state.logsLines];
      state.logSearchQuery = '';
      state.logSearchIndex = -1;
      setLogSearchControls(0);
    }
  } else {
    renderLogs();
  }

  if (stickToBottom && !query) content.scrollTop = content.scrollHeight;
  state.logsUpdateDeferred = false;
  state.logsDeferredStickToBottom = false;
  return true;
}

function moveLogSearch(direction) {
  const matches = [...$('logsContent').querySelectorAll('.log-search-match')];
  if (!matches.length) return;
  state.logSearchIndex = (state.logSearchIndex + direction + matches.length) % matches.length;
  matches.forEach((match) => match.classList.remove('current'));
  const selected = matches[state.logSearchIndex];
  selected.classList.add('current');
  setLogSearchControls(matches.length);
  selected.scrollIntoView({ block: 'center', behavior: 'smooth' });
}

async function fetchLogs(forceScroll = false) {
  if (state.logsFetchInFlight || ingressRecovering) return;
  state.logsFetchInFlight = true;
  const content = $('logsContent');
  const wasNearBottom = content.scrollHeight - content.scrollTop - content.clientHeight < 80;
  try {
    const response = await fetchApi('api/logs?limit=2500', { cache: 'no-store', signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    const nextLines = Array.isArray(payload.lines) ? payload.lines.map((line) => String(line)) : [];
    const changed = !sameLogLines(state.logsLines, nextLines);
    state.logsLines = nextLines;
    state.logsTotal = Number(payload.total) || state.logsLines.length;
    $('logsMeta').textContent = `Показано строк: ${state.logsLines.length}${state.logsTotal > state.logsLines.length ? ` из ${state.logsTotal}` : ''}`;
    if (changed || forceScroll || !state.logsRenderedLines.length) {
      commitLogRender({
        forceFull: forceScroll || Boolean($('logsSearchInput').value.trim()),
        stickToBottom: forceScroll || wasNearBottom,
      });
    }
  } catch (error) {
    if (error === ingressInterrupted || ingressRecovering) return;
    $('logsMeta').textContent = 'Ошибка загрузки · повторная попытка';
    if (!state.logsLines.length && !logSelectionActive()) {
      content.textContent = `Не удалось загрузить логи: ${error.message}`;
      setLogSearchControls(0);
    } else if (logSelectionActive()) {
      state.logsUpdateDeferred = true;
    }
  } finally {
    state.logsFetchInFlight = false;
  }
}

function positionLogFileControls() {
  if (!state.logsOpen) return;
  const windowElement = document.querySelector('.logs-window');
  const controls = $('logsFileControls');
  const wrapButton = $('logsWrapToggle');
  const closeButton = $('closeLogsButton');
  const scrollControls = document.querySelector('.logs-scroll-controls');
  if (!windowElement || !controls || !wrapButton || !closeButton || !scrollControls) return;

  const windowRect = windowElement.getBoundingClientRect();
  const wrapRect = wrapButton.getBoundingClientRect();
  const closeRect = closeButton.getBoundingClientRect();
  const scrollRect = scrollControls.getBoundingClientRect();
  const measuredGap = wrapRect.top - closeRect.bottom;
  const gap = Math.max(12, Math.min(32, measuredGap > 0 ? measuredGap : 16));
  controls.style.top = `${Math.round(wrapRect.bottom - windowRect.top + gap)}px`;
  if (window.matchMedia('(max-width: 470px)').matches) {
    controls.style.right = getComputedStyle(scrollControls).right;
  } else {
    controls.style.right = `${Math.max(12, Math.round(windowRect.right - scrollRect.right))}px`;
  }
}

function openLogs(event) {
  event?.preventDefault();
  event?.stopPropagation();
  if (state.logsOpen) return;
  closeChangelog();
  state.logsOpen = true;
  $('logsModal').classList.remove('hidden');
  document.body.classList.add('modal-open');
  window.requestAnimationFrame(positionLogFileControls);
  fetchLogs(true);
  window.clearInterval(state.logsTimer);
  state.logsTimer = window.setInterval(() => fetchLogs(false), 2000);
}

function closeLogs() {
  state.logsOpen = false;
  $('logsModal').classList.add('hidden');
  document.body.classList.remove('modal-open');
  window.clearInterval(state.logsTimer);
  state.logsTimer = null;
  fetchStatus(true);
}

function scrollLogsToStart() {
  $('logsContent').scrollTo({ top: 0, behavior: 'smooth' });
}

function scrollLogsToEnd() {
  const content = $('logsContent');
  content.scrollTo({ top: content.scrollHeight, behavior: 'smooth' });
}

function setLogWrapDisabled(disabled) {
  state.logWrapDisabled = Boolean(disabled);
  const content = $('logsContent');
  const button = $('logsWrapToggle');
  content.classList.toggle('no-wrap', state.logWrapDisabled);
  button.classList.toggle('active', state.logWrapDisabled);
  button.setAttribute('aria-pressed', String(state.logWrapDisabled));
  const action = state.logWrapDisabled ? 'Включить перенос строк' : 'Выключить перенос строк';
  button.setAttribute('aria-label', action);
  button.title = action;
}

function toggleLogWrap() {
  setLogWrapDisabled(!state.logWrapDisabled);
}

function openChangelog() {
  if (state.changelogOpen) return;
  state.changelogOpen = true;
  $('changelogPopover').classList.remove('hidden');
  $('versionBadge').setAttribute('aria-expanded', 'true');
}

function closeChangelog() {
  state.changelogOpen = false;
  $('changelogPopover').classList.add('hidden');
  $('versionBadge').setAttribute('aria-expanded', 'false');
}

function toggleChangelog(event) {
  event?.preventDefault();
  event?.stopPropagation();
  if (state.changelogOpen) closeChangelog();
  else openChangelog();
}

function statusRefreshPaused() {
  return state.logsOpen
    || $('autoSwitchPreferredCountry').matches(':focus')
    || $('autoSwitchPreferredProtocol').matches(':focus')
    || $('switchingPreset').matches(':focus')
    || $('protocolFilter').matches(':focus');
}

async function fetchStatus(force = false) {
  if (ingressRecovering || (!force && state.statusController)) return;
  if (!force && statusRefreshPaused()) {
    state.statusRefreshDeferred = true;
    return;
  }
  state.statusController?.abort();
  const controller = new AbortController();
  state.statusController = controller;
  const timer = window.setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetchApi('api/status', { cache: 'no-store', signal: controller.signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    if (controller !== state.statusController) return;
    render(payload);
    state.statusRefreshDeferred = false;
  } catch (error) {
    if (controller !== state.statusController || error === ingressInterrupted || ingressRecovering) return;
    $('statusDot').className = 'status-dot bad';
    $('xrayState').textContent = 'Интерфейс недоступен';
    toast(`Ошибка: ${error.message}`, true);
  } finally {
    window.clearTimeout(timer);
    if (state.statusController === controller) state.statusController = null;
  }
}

function formatThroughput(value) {
  const numeric = Number(value);
  const safe = Number.isFinite(numeric) && numeric > 0 ? numeric : 0;
  return `${safe.toFixed(1)} МБ/с`;
}

function renderThroughput(payload) {
  const badge = $('throughputBadge');
  const valueNode = $('throughputValue');
  if (!badge || !valueNode) return;
  const activeSlot = state.payload?.blue_green?.active_slot;
  const available = payload?.available && payload.measured !== false && (!activeSlot || activeSlot === payload.slot);
  valueNode.textContent = available
    ? formatThroughput(payload.megabytes_per_second) : '— МБ/с';
  const slot = payload?.slot || state.payload?.blue_green?.active_slot || '—';
  badge.title = available
    ? `Входящая скорость активного слота [${slot}]`
    : (payload?.error || 'Входящая скорость активного слота недоступна');
}

async function fetchThroughput() {
  if (state.throughputFetchInFlight || ingressRecovering) return;
  state.throughputFetchInFlight = true;
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetchApi('api/throughput', { cache: 'no-store', signal: controller.signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    renderThroughput(await response.json());
  } catch (error) {
    if (error === ingressInterrupted || ingressRecovering) return;
    renderThroughput({ available: false });
  } finally {
    window.clearTimeout(timeout);
    state.throughputFetchInFlight = false;
  }
}

async function post(path, body = {}) {
  const response = await fetchApi(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
  return payload;
}

function toast(message, isError = false) {
  const element = $('toast');
  element.textContent = message;
  element.className = `toast visible${isError ? ' error' : ''}`;
  window.clearTimeout(toast.timer);
  toast.timer = window.setTimeout(() => { element.className = 'toast'; }, 5000);
}

async function toggleTraffic() {
  const router = state.payload?.router;
  if (!router || typeof router.rule_enabled !== 'boolean') return;
  const desired = !router.rule_enabled;
  try {
    $('trafficButton').disabled = true;
    toast(desired ? 'Включение внешнего правила…' : 'Отключение внешнего правила…');
    await post('api/traffic', { enabled: desired });
    toast(desired ? 'Внешнее правило включено' : 'Внешнее правило приостановлено');
    await fetchStatus();
  } catch (error) {
    toast(`Ошибка управления: ${error.message}`, true);
    await fetchStatus();
  }
}

async function stopDrainingSlot(slot) {
  if (!slot) return;
  try {
    toast(`Принудительное завершение ${slot}…`);
    await post('api/drain/stop', { slot });
    toast(`Слот ${slot} остановлен`);
    await fetchStatus();
  } catch (error) {
    toast(`Ошибка: ${error.message}`, true);
  }
}

function rawLogsText() {
  return state.logsLines.length ? `${state.logsLines.join('\n')}\n` : '';
}

async function copyLogs() {
  const text = rawLogsText();
  try {
    await navigator.clipboard.writeText(text);
  } catch (_error) {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }
  toast('Скопировано в буфер обмена');
}

function downloadLogs() {
  toast('Выгрузка в файл...');
  const blob = new Blob([rawLogsText()], { type: 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = '';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function selectCandidate(id) {
  if (state.switchInFlight || state.modeInFlight || state.payload?.jobs?.switch?.running) return;
  const target = state.payload?.candidates?.find((item) => item.id === id);
  if (!target) return;
  state.switchInFlight = true;
  const name = $('activeName');
  const previousName = name.textContent;
  name.textContent = target.name;
  name.classList.add('switching');
  renderCandidates(state.payload);
  try {
    toast('Переключение outbound…');
    await post('api/select', { id });
    toast('Outbound переключён');
  } catch (error) {
    name.textContent = previousName;
    toast(`Ошибка: ${error.message}`, true);
  } finally {
    name.classList.remove('switching');
    state.switchInFlight = false;
    await fetchStatus(true);
  }
}

async function testCandidates(id = '') {
  try {
    await post('api/test', id ? { id } : {});
    toast(id ? 'Запущена проверка outbound' : 'Запущена проверка всех outbound');
    await fetchStatus();
  } catch (error) { toast(`Ошибка: ${error.message}`, true); }
}

async function refreshSubscription() {
  try {
    await post('api/refresh');
    toast('Обновление подписки запущено');
    await fetchStatus();
  } catch (error) { toast(`Ошибка: ${error.message}`, true); }
}

async function convertSubscription() {
  const button = $('convertSubscription');
  try {
    button.disabled = true;
    toast('Конвертация подписки…');
    const response = await fetchApi('api/subscription/convert', { cache: 'no-store' });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.error || `HTTP ${response.status}`);
    }

    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = 'Sing-box subscription.json';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);

    const converted = Number.parseInt(response.headers.get('X-XPM-Converted-Count') || '0', 10);
    const skipped = Number.parseInt(response.headers.get('X-XPM-Skipped-Count') || '0', 10);
    const suffix = skipped > 0 ? ` · пропущено: ${skipped}` : '';
    toast(converted > 0 ? `Сконвертировано: ${converted} outbounds${suffix}` : 'Sing-box подписка скачана');
  } catch (error) {
    toast(`Ошибка конвертации: ${error.message}`, true);
  } finally {
    button.disabled = false;
  }
}

async function toggleSlotMode() {
  if (state.modeInFlight || state.switchInFlight) return;
  const dualEnabled = Boolean(state.payload?.blue_green?.dual_slot_enabled);
  const desired = !dualEnabled;
  const label = desired ? 'двухслотовый' : 'однослотовый';
  if (!window.confirm(`Переключить Xray в ${label} режим? Все процессы Xray будут перезапущены.`)) return;
  state.modeInFlight = true;
  try {
    $('slotModeButton').disabled = true;
    toast(`Переключение в ${label} режим…`);
    await post('api/mode', { dual_slot_enabled: desired });
    toast(`Включён ${label} режим`);
  } catch (error) {
    toast(`Ошибка смены режима: ${error.message}`, true);
  } finally {
    state.modeInFlight = false;
    await fetchStatus(true);
  }
}

function showRestartModal(changes) {
  state.restartChanges = changes;
  $('restartModal').classList.remove('hidden');
}

function hideRestartModal() {
  state.restartChanges = null;
  $('restartModal').classList.add('hidden');
}

async function saveSettings(changes, successMessage) {
  try {
    const result = await post('api/settings', { changes });
    if (result.restart_required?.length) {
      showRestartModal(changes);
      return false;
    }
    toast(successMessage);
    if (!result.supervisor_synced && result.supervisor_error) {
      console.warn(result.supervisor_error);
    }
    await fetchStatus();
    return true;
  } catch (error) {
    toast(`Ошибка сохранения: ${error.message}`, true);
    return false;
  }
}

async function saveAutoChecker() {
  const changes = autoCheckerFormValues();
  const previousCountry = state.savedAutoChecker?.auto_switch_preferred_country || '';
  const previousProtocol = state.savedAutoChecker?.auto_switch_preferred_protocol || '';
  const preferredCountryChanged = changes.auto_switch_preferred_country !== previousCountry;
  const preferredProtocolChanged = changes.auto_switch_preferred_protocol !== previousProtocol;
  const ordinaryChanges = { ...changes };
  delete ordinaryChanges.auto_switch_preferred_country;
  delete ordinaryChanges.auto_switch_preferred_protocol;
  $('autoSwitchExcluded').value = changes.auto_switch_excluded;

  try {
    const settingsResult = await post('api/settings', { changes: ordinaryChanges });
    if (settingsResult.restart_required?.length) {
      showRestartModal(ordinaryChanges);
      return;
    }
    if (!settingsResult.supervisor_synced && settingsResult.supervisor_error) {
      console.warn(settingsResult.supervisor_error);
    }

    let message = 'Настройки авто-чекера сохранены';
    if (preferredCountryChanged || preferredProtocolChanged) {
      const preferenceResult = await post('api/preferences', {
        country: changes.auto_switch_preferred_country,
        protocol: changes.auto_switch_preferred_protocol,
      });
      message = preferenceResult.message || message;
    }

    state.savedAutoChecker = { ...changes };
    state.preferredCountryDraft = null;
    state.preferredProtocolDraft = null;
    updateSaveButtons();
    toast(message);
    await fetchStatus(true);
  } catch (error) {
    toast(`Ошибка сохранения: ${error.message}`, true);
    await fetchStatus(true);
  }
}

async function saveSubscriptionSettings() {
  const changes = subscriptionFormValues();
  if (await saveSettings(changes, 'Настройки подписки сохранены')) {
    state.savedSubscription = { ...changes };
    updateSaveButtons();
  }
}

function scheduleFilterSave() {
  if (state.payload) renderCandidates(state.payload);
  window.clearTimeout(state.filterSaveTimer);
  state.filterSaveTimer = window.setTimeout(() => {
    const ui = currentUiSettings();
    saveSettings({
      ui_sort: ui.sort,
      ui_protocol_filter: ui.protocol_filter,
      ui_max_ping_ms: ui.max_ping_ms,
      ui_hide_unavailable: ui.hide_unavailable,
      ui_hide_excluded: ui.hide_excluded,
    }, 'Фильтры сохранены');
  }, 500);
}

$('coreUpdateBadge').addEventListener('click', installCore);
$('throughputBadge').addEventListener('click', (event) => {
  const id = event.currentTarget.dataset.nextId;
  if (id) selectCandidate(id);
});
$('switchHistoryToggle').addEventListener('click', toggleSwitchHistory);
$('switchHistoryChart').addEventListener('pointermove', inspectSwitchHistory);
$('switchHistoryChart').addEventListener('pointerdown', inspectSwitchHistory);
$('switchHistoryChart').addEventListener('pointerleave', () => { $('switchHistoryTooltip').hidden = true; });
const switchChartResize = new ResizeObserver(() => {
  renderSwitchHistory();
  paintSwitchReveal();
});
switchChartResize.observe($('heroInfoStage'));
switchChartResize.observe($('switchHistoryChart'));
$('versionBadge').addEventListener('click', toggleChangelog);
$('closeChangelogButton').addEventListener('click', (event) => { event.stopPropagation(); closeChangelog(); });
$('logsButton').addEventListener('click', openLogs);
$('closeLogsButton').addEventListener('click', closeLogs);
$('logsTopButton').addEventListener('click', scrollLogsToStart);
$('logsBottomButton').addEventListener('click', scrollLogsToEnd);
$('logsSearchPrevious').addEventListener('click', () => moveLogSearch(-1));
$('logsSearchNext').addEventListener('click', () => moveLogSearch(1));
$('logsWrapToggle').addEventListener('click', toggleLogWrap);
$('logsSearchInput').addEventListener('input', () => {
  state.logSearchIndex = -1;
  renderLogs({ scrollToMatch: true, queryChanged: true });
});
$('logsSearchInput').addEventListener('keydown', (event) => {
  if (event.key !== 'Enter') return;
  event.preventDefault();
  moveLogSearch(event.shiftKey ? -1 : 1);
});
document.addEventListener('selectionchange', () => {
  if (!state.logsOpen || !state.logsUpdateDeferred || logSelectionActive()) return;
  window.requestAnimationFrame(() => {
    if (!state.logsOpen || logSelectionActive()) return;
    commitLogRender({ stickToBottom: state.logsDeferredStickToBottom });
  });
});
document.addEventListener('click', (event) => {
  if (!state.changelogOpen) return;
  const target = event.target instanceof Element ? event.target : null;
  if (target?.closest('#changelogPopover, #versionBadge')) return;
  closeChangelog();
});
$('logsModal').addEventListener('click', (event) => {
  if (event.target === $('logsModal')) closeLogs();
});
document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape') return;
  if (state.logsOpen) closeLogs();
  else if (state.changelogOpen) closeChangelog();
  else if (switchChart.open) toggleSwitchHistory();
});
$('testAllButton').addEventListener('click', () => testCandidates());
$('refreshButton').addEventListener('click', refreshSubscription);
$('convertSubscription').addEventListener('click', convertSubscription);
$('slotModeButton').addEventListener('click', toggleSlotMode);
$('trafficButton').addEventListener('click', toggleTraffic);
$('stopDrainTopButton').addEventListener('click', () => stopDrainingSlot($('stopDrainTopButton').dataset.stopSlot));
$('logsCopyButton').addEventListener('click', copyLogs);
$('logsDownloadButton').addEventListener('click', downloadLogs);
$('copyRouterKey').addEventListener('click', async () => {
  const key = $('routerPublicKey').textContent.trim();
  if (!key) return;
  try {
    await navigator.clipboard.writeText(key);
    toast('Публичный ключ скопирован');
  } catch (_error) {
    window.getSelection()?.selectAllChildren($('routerPublicKey'));
    toast('Ключ выделен — скопируйте его вручную');
  }
});
$('saveAutoChecker').addEventListener('click', saveAutoChecker);
$('saveSubscription').addEventListener('click', saveSubscriptionSettings);
['autoCheckerEnabled', 'autoSwitchBestEnabled', 'excludedCheckStrategy', 'switchingPreset', 'autoCheckInterval', 'autoCheckFailures', 'autoCheckMaxLatency', 'autoBestCheckInterval', 'autoSwitchExcluded', 'autoSwitchMinPingDelta'].forEach((id) => {
  $(id).addEventListener(['autoCheckerEnabled', 'autoSwitchBestEnabled', 'excludedCheckStrategy', 'switchingPreset'].includes(id) ? 'change' : 'input', updateSaveButtons);
});
$('autoSwitchPreferredCountry').addEventListener('change', () => {
  state.preferredCountryDraft = $('autoSwitchPreferredCountry').value;
  updateSaveButtons();
});
$('autoSwitchPreferredCountry').addEventListener('blur', () => {
  if (state.statusRefreshDeferred) fetchStatus(true);
});
$('autoSwitchPreferredProtocol').addEventListener('change', () => {
  state.preferredProtocolDraft = $('autoSwitchPreferredProtocol').value;
  updateSaveButtons();
});
$('autoSwitchPreferredProtocol').addEventListener('blur', () => {
  if (state.statusRefreshDeferred) fetchStatus(true);
});
$('switchingPreset').addEventListener('blur', () => {
  if (state.statusRefreshDeferred) fetchStatus(true);
});
['subscriptionUrl', 'subscriptionInterval'].forEach((id) => $(id).addEventListener('input', updateSaveButtons));
['sortSelect', 'protocolFilter', 'maxPing', 'hideUnavailable', 'hideExcluded'].forEach((id) => {
  $(id).addEventListener(id === 'maxPing' ? 'input' : 'change', scheduleFilterSave);
});
$('protocolFilter').addEventListener('blur', () => {
  if (state.statusRefreshDeferred) fetchStatus(true);
});
$('applyRestartButton').addEventListener('click', () => {
  hideRestartModal();
  toast('Настройки сохранены. Перезапустите приложение из Home Assistant.', true);
});
$('saveOnlyButton').addEventListener('click', hideRestartModal);
$('cancelRestartButton').addEventListener('click', hideRestartModal);
window.addEventListener('resize', () => window.requestAnimationFrame(positionLogFileControls));

function refreshVisiblePanel() {
  if (document.hidden) return;
  if (ingressRecovering) {
    scheduleIngressRecovery();
    return;
  }
  fetchStatus(true);
  fetchThroughput();
  if (state.logsOpen) fetchLogs();
}
document.addEventListener('visibilitychange', refreshVisiblePanel);
window.addEventListener('pageshow', (event) => {
  if (event.persisted) refreshVisiblePanel();
});

async function pollStatus() {
  await fetchStatus();
  window.setTimeout(pollStatus, $('heroCard').classList.contains('starting') ? 1000 : 3000);
}
const initialStatus = $('initialStatus').textContent;
if (initialStatus.startsWith('{')) render(JSON.parse(initialStatus));
document.querySelector('main.shell').style.removeProperty('visibility');
pollStatus();
fetchThroughput();
setInterval(fetchThroughput, 1000);
