'use strict';

const CATEGORY_ORDER = ['Exposure & colour', 'Video', 'Livestream'];
const HLS_URL = '/hls/live/gopro/index.m3u8';

const ui = {};

const state = {
  settings: new Map(),
  streamBusy: false,
  pollErrorShown: false,
  refreshBusy: false,
  preview: {
    active: false,
    mode: null,
    hls: null,
    recover: 0,
  },
};

function byId(id) {
  return document.getElementById(id);
}

function setText(id, text) {
  const el = byId(id);
  if (el) el.textContent = text;
}

async function api(path, options = {}) {
  const init = {
    method: options.method || 'GET',
    headers: {},
  };
  if (options.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (err) {
    throw new Error('Cannot reach the server');
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (err) {
      data = null;
    }
  }
  if (!response.ok) {
    const message = data && data.error ? data.error : `Request failed (${response.status})`;
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

function showToast(message, kind = 'error') {
  const root = byId('toast-root');
  if (!root) return;
  while (root.children.length >= 4) {
    root.removeChild(root.firstChild);
  }
  const toast = document.createElement('div');
  toast.className = `toast toast-${kind}`;
  toast.textContent = message;
  root.appendChild(toast);
  window.setTimeout(() => {
    toast.classList.add('hiding');
    window.setTimeout(() => {
      if (toast.parentNode === root) root.removeChild(toast);
    }, 260);
  }, kind === 'error' ? 6000 : 3500);
}

function setConnection(mode) {
  const pill = byId('connection-pill');
  if (!pill) return;
  pill.classList.remove('pill-ok', 'pill-warn', 'pill-muted');
  if (mode === 'online') {
    pill.textContent = 'Online';
    pill.classList.add('pill-ok');
  } else if (mode === 'offline') {
    pill.textContent = 'Reconnecting…';
    pill.classList.add('pill-warn');
  } else {
    pill.textContent = 'Connecting…';
    pill.classList.add('pill-muted');
  }
}

function showPreviewOverlay(message, options = {}) {
  const overlay = byId('preview-overlay');
  const text = byId('preview-message');
  const link = byId('preview-link');
  if (!overlay || !text) return;
  text.textContent = message;
  overlay.hidden = false;
  overlay.classList.toggle('preview-overlay-error', Boolean(options.error));
  if (link) link.hidden = !options.link;
}

function hidePreviewOverlay() {
  const overlay = byId('preview-overlay');
  if (overlay) overlay.hidden = true;
}

function setPreviewBadge(text, kind) {
  const badge = byId('preview-badge');
  const card = document.querySelector('.preview-card');
  if (badge) {
    badge.textContent = text;
    badge.classList.remove('pill-muted', 'pill-live', 'pill-warn', 'pill-error');
    badge.classList.add(`pill-${kind}`);
  }
  if (card) card.classList.toggle('is-live', kind === 'live');
}

function destroyPreview() {
  const preview = state.preview;
  if (preview.hls) {
    try {
      preview.hls.destroy();
    } catch (err) {
      preview.hls = null;
    }
    preview.hls = null;
  }
  const video = byId('stream-video');
  if (video) {
    try {
      video.pause();
    } catch (err) {
      // ignore media teardown errors when no source is attached
    }
    video.removeAttribute('src');
    try {
      video.load();
    } catch (err) {
      // ignore browsers that reject load()
    }
  }
  preview.active = false;
  preview.mode = null;
  preview.recover = 0;
}

function handleHlsFatalError(hls, data) {
  const preview = state.preview;
  const Hls = window.Hls;
  const errorTypes = (Hls && Hls.ErrorTypes) || {};
  if (preview.recover < 1) {
    if (data && data.type === errorTypes.MEDIA_ERROR) {
      preview.recover += 1;
      showPreviewOverlay('Recovering live preview…');
      setPreviewBadge('Connecting…', 'warn');
      hls.recoverMediaError();
      return;
    }
    if (data && data.type === errorTypes.NETWORK_ERROR) {
      preview.recover += 1;
      showPreviewOverlay('Reconnecting to live preview…');
      setPreviewBadge('Connecting…', 'warn');
      hls.startLoad();
      return;
    }
  }
  const detail = data && data.details ? ` (${data.details})` : '';
  showPreviewOverlay(`Live preview failed to load${detail}`, { error: true, link: true });
  setPreviewBadge('Error', 'error');
}

function startPreview() {
  const preview = state.preview;
  if (preview.active) return;
  const video = byId('stream-video');
  if (!video) return;
  preview.active = true;
  preview.mode = null;
  preview.hls = null;
  preview.recover = 0;
  setPreviewBadge('Connecting…', 'warn');
  showPreviewOverlay('Connecting to live preview…');

  const Hls = window.Hls;
  if (Hls && typeof Hls.isSupported === 'function' && Hls.isSupported()) {
    preview.mode = 'hls';
    try {
      const hls = new Hls({
        liveSyncDurationCount: 3,
        lowLatencyMode: false,
      });
      preview.hls = hls;
      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        if (state.preview.hls !== hls) return;
        const playPromise = video.play();
        if (playPromise && typeof playPromise.catch === 'function') playPromise.catch(() => {});
      });
      hls.on(Hls.Events.ERROR, (_event, data) => {
        if (state.preview.hls !== hls) return;
        if (!data || !data.fatal) return;
        handleHlsFatalError(hls, data);
      });
      hls.loadSource(HLS_URL);
      hls.attachMedia(video);
    } catch (err) {
      preview.active = false;
      preview.hls = null;
      preview.mode = null;
      setPreviewBadge('Error', 'error');
      showPreviewOverlay('Live preview failed to load', { error: true, link: true });
    }
    return;
  }

  if (typeof video.canPlayType === 'function' && video.canPlayType('application/vnd.apple.mpegurl')) {
    preview.mode = 'native';
    video.src = HLS_URL;
    const playPromise = video.play();
    if (playPromise && typeof playPromise.catch === 'function') playPromise.catch(() => {});
    return;
  }

  preview.mode = 'unsupported';
  setPreviewBadge('Unsupported', 'error');
  showPreviewOverlay('HLS preview is not supported in this browser', { error: true, link: true });
}

function updatePreview(camera) {
  const preview = state.preview;
  const livestream = (camera && camera.livestream) || {};
  if (livestream.streaming) {
    if (!preview.active) startPreview();
    return;
  }
  if (preview.active) destroyPreview();
  if (livestream.failed) {
    setPreviewBadge(livestream.state_name || 'Failed', 'error');
    showPreviewOverlay(livestream.description || 'Livestream failed', { error: true });
  } else {
    setPreviewBadge('Offline', 'muted');
    showPreviewOverlay('Start the stream to see the live preview');
  }
}

function renderCamera(camera) {
  const cam = camera || {};
  const battery = typeof cam.battery === 'number' ? cam.battery : -1;
  const batteryText = battery >= 0 ? `${battery}%` : '—';
  if (battery >= 0 && typeof cam.battery_bars === 'number' && cam.battery_bars >= 0) {
    setText('battery-value', `${batteryText} · ${cam.battery_bars}/3`);
  } else {
    setText('battery-value', batteryText);
  }

  const modeParts = [];
  if (cam.flatmode_name) {
    modeParts.push(cam.flatmode_name);
  } else if (typeof cam.flatmode === 'number' && cam.flatmode >= 0) {
    modeParts.push(`flatmode ${cam.flatmode}`);
  }
  if (cam.preset_group_name) modeParts.push(cam.preset_group_name);
  setText('mode-value', modeParts.length ? modeParts.join(' · ') : '—');

  const livestream = cam.livestream || {};
  const stateName = livestream.state_name || 'unknown';
  setText('livestream-value', stateName);
  setText('livestream-description', livestream.description || '—');

  const pill = byId('livestream-pill');
  if (pill) {
    pill.classList.toggle('pill-live', Boolean(livestream.streaming));
    pill.classList.toggle('pill-error', Boolean(livestream.failed));
  }
  updatePreview(cam);
}

function isOnOff(setting) {
  if (!setting.options || setting.options.length !== 2) return false;
  const labels = new Map(setting.options.map((opt) => [Number(opt.value), String(opt.label).toLowerCase()]));
  return labels.get(0) === 'off' && labels.get(1) === 'on';
}

function buildSelect(setting, row, status) {
  const select = document.createElement('select');
  select.id = `setting-${setting.key}`;
  const options = setting.options ? setting.options.slice() : [];
  if (!options.some((opt) => Number(opt.value) === Number(setting.value))) {
    options.push({ value: setting.value, label: String(setting.label != null ? setting.label : setting.value) });
  }
  for (const opt of options) {
    const option = document.createElement('option');
    option.value = String(opt.value);
    option.textContent = opt.label;
    select.appendChild(option);
  }
  select.value = String(setting.value);
  select.addEventListener('change', () => {
    saveSetting(setting, select, row, status, Number(select.value));
  });
  return select;
}

function buildToggle(setting, row, status) {
  const wrapper = document.createElement('label');
  wrapper.className = 'toggle';
  const input = document.createElement('input');
  input.type = 'checkbox';
  input.id = `setting-${setting.key}`;
  input.checked = Number(setting.value) === 1;
  const track = document.createElement('span');
  track.className = 'toggle-track';
  const text = document.createElement('span');
  text.className = 'toggle-label';
  text.textContent = setting.label || (input.checked ? 'on' : 'off');
  input.addEventListener('change', () => {
    saveSetting(setting, input, row, status, input.checked ? 1 : 0);
  });
  wrapper.append(input, track, text);
  return wrapper;
}

function buildSettingRow(setting) {
  const row = document.createElement('div');
  row.className = 'setting-row';
  row.dataset.key = setting.key;

  const info = document.createElement('div');
  info.className = 'setting-info';
  const label = document.createElement('label');
  label.className = 'setting-name';
  label.htmlFor = `setting-${setting.key}`;
  label.textContent = setting.name;
  const meta = document.createElement('span');
  meta.className = 'setting-meta';
  meta.textContent = `${setting.key} · #${setting.id}`;
  info.append(label, meta);

  const controls = document.createElement('div');
  controls.className = 'setting-controls';
  const status = document.createElement('span');
  status.className = 'setting-status';
  status.setAttribute('aria-live', 'polite');

  const control = isOnOff(setting) ? buildToggle(setting, row, status) : buildSelect(setting, row, status);
  controls.append(control, status);
  row.append(info, controls);
  return row;
}

function renderSettings(settings, missing) {
  const root = byId('settings-root');
  if (!root) return;
  root.replaceChildren();
  state.settings = new Map(settings.map((setting) => [setting.key, setting]));

  const grouped = new Map();
  for (const setting of settings) {
    const category = setting.category || 'Other';
    if (!grouped.has(category)) grouped.set(category, []);
    grouped.get(category).push(setting);
  }

  const categories = [];
  for (const name of CATEGORY_ORDER) {
    if (grouped.has(name)) categories.push(name);
  }
  for (const name of Array.from(grouped.keys()).sort()) {
    if (!categories.includes(name)) categories.push(name);
  }

  if (!categories.length) {
    const note = document.createElement('p');
    note.className = 'loading-note';
    note.textContent = 'No settings reported by the camera.';
    root.appendChild(note);
  }

  for (const category of categories) {
    const card = document.createElement('section');
    card.className = 'category-card';
    const title = document.createElement('h3');
    title.className = 'category-title';
    title.textContent = category;
    const grid = document.createElement('div');
    grid.className = 'settings-grid';
    for (const setting of grouped.get(category)) {
      grid.appendChild(buildSettingRow(setting));
    }
    card.append(title, grid);
    root.appendChild(card);
  }

  setText('settings-summary', `${settings.length} available`);

  const missingNote = byId('missing-note');
  if (missingNote) {
    if (missing && missing.length) {
      missingNote.hidden = false;
      missingNote.textContent = `${missing.length} setting${missing.length === 1 ? '' : 's'} unavailable in the current mode: `
        + missing.map((item) => item.name).join(', ');
    } else {
      missingNote.hidden = true;
      missingNote.textContent = '';
    }
  }
}

async function saveSetting(setting, control, row, status, newValue) {
  const previous = setting.value;
  control.disabled = true;
  row.classList.remove('saved', 'error');
  status.className = 'setting-status saving';
  status.textContent = 'Saving…';
  status.title = '';
  try {
    const data = await api(`/api/settings/${encodeURIComponent(setting.key)}`, {
      method: 'POST',
      body: { value: newValue },
    });
    const saved = data && data.setting ? data.setting : null;
    if (saved) {
      Object.assign(setting, saved);
      state.settings.set(setting.key, setting);
      control.value = String(setting.value);
    } else {
      setting.value = newValue;
    }
    if (control.type === 'checkbox') {
      control.checked = Number(setting.value) === 1;
      const label = control.parentNode ? control.parentNode.querySelector('.toggle-label') : null;
      if (label) label.textContent = setting.label || (control.checked ? 'on' : 'off');
    } else if (setting.options && !setting.options.some((opt) => Number(opt.value) === Number(setting.value))) {
      const extra = document.createElement('option');
      extra.value = String(setting.value);
      extra.textContent = setting.label || String(setting.value);
      control.appendChild(extra);
      control.value = String(setting.value);
    }
    status.className = 'setting-status saved';
    status.textContent = 'Saved';
    row.classList.add('saved');
    window.setTimeout(() => {
      if (status.textContent === 'Saved') {
        status.textContent = '';
        status.className = 'setting-status';
      }
    }, 1800);
  } catch (err) {
    control.disabled = false;
    if (control.type === 'checkbox') {
      control.checked = Number(previous) === 1;
      const label = control.parentNode ? control.parentNode.querySelector('.toggle-label') : null;
      if (label) label.textContent = setting.label || (control.checked ? 'on' : 'off');
    } else {
      control.value = String(previous);
    }
    status.className = 'setting-status error';
    status.textContent = 'Error';
    status.title = err.message;
    row.classList.add('error');
    showToast(err.message, 'error');
    return;
  }
  control.disabled = false;
}

async function loadState() {
  setConnection('loading');
  try {
    const data = await api('/api/state');
    state.pollErrorShown = false;
    setConnection('online');
    renderCamera(data.camera);
    renderSettings(data.settings || [], data.missing || []);
  } catch (err) {
    setConnection('offline');
    showToast(err.message, 'error');
  }
}

async function pollStatus() {
  if (document.hidden) return;
  try {
    const data = await api('/api/status');
    state.pollErrorShown = false;
    setConnection('online');
    renderCamera(data.camera);
  } catch (err) {
    setConnection('offline');
    if (!state.pollErrorShown) {
      state.pollErrorShown = true;
      showToast(err.message, 'error');
    }
  }
}

function setStreamBusy(busy, label) {
  state.streamBusy = busy;
  for (const id of ['start-button', 'stop-button', 'release-button', 'sleep-button']) {
    const button = byId(id);
    if (button) button.disabled = busy;
  }
  const startButton = byId('start-button');
  if (startButton) startButton.textContent = busy && label ? label : 'Start stream';
}

function showResolvedUrl(url) {
  const el = byId('resolved-url');
  if (!el) return;
  el.hidden = false;
  el.textContent = `Streaming to ${url}`;
}

async function handleStartStream(event) {
  event.preventDefault();
  if (state.streamBusy) return;
  const form = byId('start-form');
  if (!form) return;
  const payload = {
    resolution: form.elements.resolution.value,
    encode: Boolean(form.elements.encode.checked),
  };
  const lens = form.elements.lens.value;
  if (lens) payload.lens = lens;
  const ssid = form.elements.ssid.value.trim();
  if (ssid) payload.ssid = ssid;
  const url = form.elements.url.value.trim();
  if (url) payload.url = url;

  const bitrateFields = [
    ['min_bitrate', 'min-bitrate'],
    ['max_bitrate', 'max-bitrate'],
    ['start_bitrate', 'start-bitrate'],
  ];
  for (const [key, fieldName] of bitrateFields) {
    const raw = form.elements[fieldName].value.trim();
    const value = Number(raw);
    if (!raw || !Number.isInteger(value) || value < 0) {
      showToast(`${key.replace('_', ' ')} must be a non-negative integer`, 'error');
      return;
    }
    payload[key] = value;
  }

  setStreamBusy(true, 'Starting…');
  try {
    const data = await api('/api/stream/start', { method: 'POST', body: payload });
    if (data && data.camera) renderCamera(data.camera);
    if (data && data.url) showResolvedUrl(data.url);
    showToast(data && data.url ? `Streaming to ${data.url}` : 'Stream started', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    setStreamBusy(false);
  }
}

async function handleStopStream() {
  if (state.streamBusy) return;
  setStreamBusy(true);
  try {
    const data = await api('/api/stream/stop', { method: 'POST', body: {} });
    if (data && data.camera) renderCamera(data.camera);
    showToast('Stream stopped', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    setStreamBusy(false);
  }
}

async function handleRelease() {
  if (state.streamBusy) return;
  setStreamBusy(true);
  try {
    await api('/api/stream/release', { method: 'POST', body: {} });
    showToast('Wi-Fi released; livestream reset', 'success');
    await pollStatus();
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    setStreamBusy(false);
  }
}

async function handleSleep() {
  if (state.streamBusy) return;
  setStreamBusy(true);
  try {
    await api('/api/camera/sleep', { method: 'POST', body: {} });
    showToast('Camera going to sleep', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    setStreamBusy(false);
  }
}

async function handleRefresh() {
  if (state.refreshBusy) return;
  state.refreshBusy = true;
  ui.refreshButton.disabled = true;
  try {
    await loadState();
  } finally {
    state.refreshBusy = false;
    ui.refreshButton.disabled = false;
  }
}

function init() {
  ui.refreshButton = byId('refresh-button');
  const video = byId('stream-video');
  if (video) {
    video.addEventListener('playing', () => {
      if (!state.preview.active) return;
      state.preview.recover = 0;
      hidePreviewOverlay();
      setPreviewBadge('Live', 'live');
    });
    video.addEventListener('error', () => {
      if (!state.preview.active || state.preview.mode !== 'native') return;
      setPreviewBadge('Error', 'error');
      showPreviewOverlay('Live preview failed to load', { error: true, link: true });
    });
  }
  const form = byId('start-form');
  if (form) form.addEventListener('submit', handleStartStream);
  const stopButton = byId('stop-button');
  if (stopButton) stopButton.addEventListener('click', handleStopStream);
  const releaseButton = byId('release-button');
  if (releaseButton) releaseButton.addEventListener('click', handleRelease);
  const sleepButton = byId('sleep-button');
  if (sleepButton) sleepButton.addEventListener('click', handleSleep);
  if (ui.refreshButton) ui.refreshButton.addEventListener('click', handleRefresh);

  loadState();
  window.setInterval(pollStatus, 2000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) pollStatus();
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
