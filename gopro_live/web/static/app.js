'use strict';

const CATEGORY_ORDER = ['Exposure & colour', 'Video', 'Livestream'];
const HLS_URL = '/hls/live/gopro/index.m3u8';
const THEME_KEY = 'gopro-theme';
const SOUND_LIMIT_KEY = 'gopro-sound-limit-db';
const DEFAULT_SOUND_LIMIT = -12;
const SVG_NS = 'http://www.w3.org/2000/svg';
const GLANCE_KEYS = {
  'Exposure & colour': ['protune', 'wb', 'ev'],
  Video: ['resolution', 'fps', 'lens'],
  Livestream: ['stream-res', 'stream-window', 'stream-bitrate'],
};
const SHORT_NAMES = {
  protune: 'Protune',
  wb: 'WB',
  ev: 'EV',
  resolution: 'Res',
  fps: 'FPS',
  lens: 'Lens',
  'stream-res': 'Res',
  'stream-window': 'Window',
  'stream-bitrate': 'Bitrate',
};

const ui = {};
const mediaQuery = typeof window.matchMedia === 'function'
  ? window.matchMedia('(prefers-color-scheme: dark)')
  : null;

const state = {
  settings: new Map(),
  streamBusy: false,
  pollErrorShown: false,
  refreshBusy: false,
  resolvedUrl: '',
  filtering: false,
  categoryOpen: new Map(),
  preview: {
    active: false,
    mode: null,
    hls: null,
    recover: 0,
  },
  soundLimit: DEFAULT_SOUND_LIMIT,
  monitor: {
    available: false,
    online: false,
    error: 'monitor not configured',
    tracks: [],
    readers: 0,
    inbound_bps: null,
    outbound_bps: null,
  },
  playback: {
    fps: null,
    frames: 0,
    windowStart: 0,
    rvfcHandle: null,
  },
};

const audio = {
  ctx: null,
  source: null,
  analyser: null,
  gain: null,
  data: null,
  failed: false,
  unmuted: false,
  timer: null,
  smoothedDb: -60,
  alert: false,
  stateKey: '',
  aboveSince: 0,
  belowSince: 0,
  lastToastAt: 0,
};

function byId(id) {
  return document.getElementById(id);
}

function setText(id, text) {
  const el = byId(id);
  if (el) el.textContent = text;
}

function nowMs() {
  return window.performance && typeof window.performance.now === 'function'
    ? window.performance.now()
    : Date.now();
}

function makeIcon(id, className = 'icon') {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('class', className);
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(SVG_NS, 'use');
  use.setAttribute('href', `#${id}`);
  svg.appendChild(use);
  return svg;
}

/* Theme */
function getStoredThemePref() {
  try {
    const stored = localStorage.getItem(THEME_KEY);
    if (stored === 'light' || stored === 'dark' || stored === 'system') return stored;
  } catch (err) {
    // storage can be unavailable in private or restricted contexts
  }
  const current = document.documentElement.dataset.themePref;
  return current === 'light' || current === 'dark' || current === 'system' ? current : 'system';
}

function resolveTheme(pref) {
  if (pref === 'system') return mediaQuery && mediaQuery.matches ? 'dark' : 'light';
  return pref;
}

function applyTheme(pref, persist) {
  const normalized = pref === 'light' || pref === 'dark' ? pref : 'system';
  document.documentElement.dataset.theme = resolveTheme(normalized);
  document.documentElement.dataset.themePref = normalized;
  if (persist) {
    try {
      localStorage.setItem(THEME_KEY, normalized);
    } catch (err) {
      // ignore storage failures; theme still applies for this session
    }
  }
  document.querySelectorAll('[data-theme-option]').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.themeOption === normalized));
  });
}

function initTheme() {
  applyTheme(getStoredThemePref(), false);
  document.querySelectorAll('[data-theme-option]').forEach((button) => {
    button.addEventListener('click', () => applyTheme(button.dataset.themeOption, true));
  });
  if (!mediaQuery) return;
  const onChange = () => {
    if (getStoredThemePref() === 'system') applyTheme('system', false);
  };
  if (typeof mediaQuery.addEventListener === 'function') {
    mediaQuery.addEventListener('change', onChange);
  } else if (typeof mediaQuery.addListener === 'function') {
    mediaQuery.addListener(onChange);
  }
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
    }, 220);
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

/* Live preview */
function showPreviewOverlay(message, options = {}) {
  const overlay = byId('preview-overlay');
  const text = byId('preview-message');
  const link = byId('preview-link');
  const playButton = byId('preview-play-button');
  if (!overlay || !text) return;
  text.textContent = message;
  overlay.hidden = false;
  overlay.classList.toggle('preview-overlay-error', Boolean(options.error));
  if (link) link.hidden = !options.link;
  if (playButton) playButton.hidden = !options.play;
}

function hidePreviewOverlay() {
  const overlay = byId('preview-overlay');
  const playButton = byId('preview-play-button');
  if (overlay) overlay.hidden = true;
  if (playButton) playButton.hidden = true;
}

function setPlayButtonVisible(visible) {
  const button = byId('preview-play-button');
  if (button) button.hidden = !visible;
}

function showPlayBlocked() {
  showPreviewOverlay('Click to start the live preview', { play: true });
  setPreviewBadge('Paused', 'warn');
}

/* Live audio metering */
function ensureAudioGraph() {
  const video = byId('stream-video');
  if (!video) return null;
  if (audio.ctx && audio.analyser) {
    video.muted = false;
    return audio;
  }
  if (audio.failed) return null;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) {
    audio.failed = true;
    video.muted = !audio.unmuted;
    return null;
  }
  try {
    const ctx = new Ctx();
    const source = ctx.createMediaElementSource(video);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0.75;
    const gain = ctx.createGain();
    gain.gain.value = audio.unmuted ? 1 : 0;
    source.connect(analyser);
    analyser.connect(gain);
    gain.connect(ctx.destination);
    audio.ctx = ctx;
    audio.source = source;
    audio.analyser = analyser;
    audio.gain = gain;
    audio.data = new Float32Array(analyser.fftSize);
    video.muted = false;
    return audio;
  } catch (err) {
    audio.failed = true;
    audio.ctx = null;
    audio.analyser = null;
    audio.gain = null;
    audio.data = null;
    video.muted = !audio.unmuted;
    return null;
  }
}

function resumeAudio() {
  const graph = ensureAudioGraph();
  if (!graph || !audio.ctx) return;
  if (audio.ctx.state === 'suspended') {
    const promise = audio.ctx.resume();
    if (promise && typeof promise.catch === 'function') promise.catch(() => {});
  }
}

function suspendAudio() {
  if (audio.ctx && audio.ctx.state === 'running') {
    const promise = audio.ctx.suspend();
    if (promise && typeof promise.catch === 'function') promise.catch(() => {});
  }
}

function updateAudioToggleButton() {
  const button = byId('audio-toggle-button');
  const use = byId('audio-toggle-use');
  if (!button) return;
  const label = audio.unmuted ? 'Mute preview audio' : 'Unmute preview audio';
  button.setAttribute('aria-label', label);
  button.setAttribute('title', label);
  button.setAttribute('aria-pressed', String(audio.unmuted));
  if (use) use.setAttribute('href', audio.unmuted ? '#i-volume-2' : '#i-volume-x');
}

function setAudioUnmuted(unmuted) {
  audio.unmuted = Boolean(unmuted);
  const graph = ensureAudioGraph();
  if (graph && audio.gain) audio.gain.gain.value = audio.unmuted ? 1 : 0;
  const video = byId('stream-video');
  if (video && (!graph || !audio.ctx)) video.muted = !audio.unmuted;
  if (audio.unmuted) resumeAudio();
  updateAudioToggleButton();
  if (audio.unmuted && state.preview.active && video && video.paused) {
    attemptVideoPlay();
  }
}

function handleAudioToggle() {
  setAudioUnmuted(!audio.unmuted);
}

function clampSoundLimit(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return DEFAULT_SOUND_LIMIT;
  return Math.max(-60, Math.min(0, Math.round(number)));
}

function loadSoundLimit() {
  try {
    const stored = localStorage.getItem(SOUND_LIMIT_KEY);
    if (stored !== null) return clampSoundLimit(stored);
  } catch (err) {
    // storage can be unavailable in private or restricted contexts
  }
  return DEFAULT_SOUND_LIMIT;
}

function setSoundLimit(value, persist) {
  const limit = clampSoundLimit(value);
  state.soundLimit = limit;
  const slider = byId('sound-limit');
  if (slider && Number(slider.value) !== limit) slider.value = String(limit);
  const output = byId('sound-limit-value');
  if (output) output.textContent = `${limit} dB`;
  const pct = ((limit + 60) / 60) * 100;
  const marker = byId('audio-threshold-marker');
  if (marker) {
    marker.style.left = `${pct}%`;
    marker.title = `Sound limit ${limit} dBFS`;
  }
  const zone = byId('audio-meter-zone');
  if (zone) zone.style.left = `${pct}%`;
  if (persist) {
    try {
      localStorage.setItem(SOUND_LIMIT_KEY, String(limit));
    } catch (err) {
      // ignore storage failures; limit still applies for this session
    }
  }
}

function monitorAudioAvailability() {
  const monitor = state.monitor;
  if (!monitor || !monitor.available) return null;
  if (!monitor.online) return false;
  if (!Array.isArray(monitor.tracks) || monitor.tracks.length === 0) return null;
  return monitor.tracks.some((track) => track && track.kind === 'audio');
}

function setAudioStateText(key, text) {
  if (audio.stateKey === key) return;
  audio.stateKey = key;
  const el = byId('audio-state-text') || byId('audio-state');
  if (el) el.textContent = text;
}

function setSoundAlert(active, now) {
  if (audio.alert === active) return;
  audio.alert = active;
  const panel = byId('audio-panel');
  const meter = byId('audio-meter');
  if (panel) panel.classList.toggle('is-sound', active);
  if (meter) meter.classList.toggle('is-sound', active);
  if (active && now - audio.lastToastAt > 10000) {
    audio.lastToastAt = now;
    showToast('Sound above limit', 'error');
  }
}

function resetAudioUI() {
  const panel = byId('audio-panel');
  const meter = byId('audio-meter');
  const readout = byId('audio-dbfs');
  const bar = byId('audio-bar');
  if (audio.alert) setSoundAlert(false, nowMs());
  if (panel) {
    panel.classList.remove('is-sound');
    panel.dataset.state = 'idle';
  }
  if (meter) {
    meter.classList.remove('is-sound');
    meter.setAttribute('aria-valuenow', '-60');
    meter.setAttribute('aria-valuetext', 'Audio level -60 dBFS');
  }
  if (readout) readout.textContent = '—';
  if (bar) bar.style.width = '0%';
  audio.smoothedDb = -60;
  audio.aboveSince = 0;
  audio.belowSince = 0;
  audio.stateKey = '';
  setAudioStateText('idle', 'No audio');
}

function startAudioMeter() {
  if (audio.timer !== null) return;
  audio.timer = window.setInterval(updateAudioMeter, 100);
  updateAudioMeter();
}

function stopAudioMeter() {
  if (audio.timer !== null) {
    window.clearInterval(audio.timer);
    audio.timer = null;
  }
}

function updateAudioMeter() {
  const panel = byId('audio-panel');
  const meter = byId('audio-meter');
  const readout = byId('audio-dbfs');
  const bar = byId('audio-bar');
  const video = byId('stream-video');
  if (!state.preview.active) {
    resetAudioUI();
    return;
  }
  if (monitorAudioAvailability() === false) {
    if (audio.alert) setSoundAlert(false, nowMs());
    audio.smoothedDb = -60;
    if (panel) {
      panel.dataset.state = 'no-audio';
      panel.classList.remove('is-sound');
    }
    if (meter) {
      meter.classList.remove('is-sound');
      meter.setAttribute('aria-valuenow', '-60');
      meter.setAttribute('aria-valuetext', 'No audio track');
    }
    if (readout) readout.textContent = '—';
    if (bar) bar.style.width = '0%';
    setAudioStateText('no-audio', 'No audio');
    return;
  }
  if (video && video.paused) {
    if (audio.alert) setSoundAlert(false, nowMs());
    audio.smoothedDb = -60;
    if (panel) panel.dataset.state = 'paused';
    if (meter) {
      meter.setAttribute('aria-valuenow', '-60');
      meter.setAttribute('aria-valuetext', 'Audio paused');
    }
    if (readout) readout.textContent = '—';
    if (bar) bar.style.width = '0%';
    setAudioStateText('paused', 'Paused');
    return;
  }
  const graph = ensureAudioGraph();
  if (!graph || !audio.analyser || !audio.data || !audio.ctx) {
    if (readout) readout.textContent = '—';
    if (bar) bar.style.width = '0%';
    if (panel) panel.dataset.state = 'unavailable';
    setAudioStateText('unavailable', 'Unavailable');
    return;
  }
  if (audio.ctx.state !== 'running') {
    if (readout) readout.textContent = '—';
    if (bar) bar.style.width = '0%';
    if (panel) panel.dataset.state = 'locked';
    if (meter) {
      meter.setAttribute('aria-valuenow', '-60');
      meter.setAttribute('aria-valuetext', 'Audio paused');
    }
    setAudioStateText('locked', 'Tap speaker to enable');
    return;
  }
  audio.analyser.getFloatTimeDomainData(audio.data);
  let sum = 0;
  for (let i = 0; i < audio.data.length; i += 1) {
    const sample = audio.data[i];
    sum += sample * sample;
  }
  const rms = Math.sqrt(sum / audio.data.length);
  const rawDb = rms > 1e-7 ? 20 * Math.log10(rms) : -Infinity;
  const displayDb = Number.isFinite(rawDb) ? Math.max(-60, Math.min(0, rawDb)) : -60;
  audio.smoothedDb = Math.max(displayDb, audio.smoothedDb - 4);
  const shownDb = audio.smoothedDb;
  if (readout) readout.textContent = shownDb <= -59.95 ? '-60.0' : shownDb.toFixed(1);
  if (bar) {
    const pct = Math.max(0, Math.min(100, ((shownDb + 60) / 60) * 100));
    bar.style.width = `${pct.toFixed(1)}%`;
  }
  if (meter) {
    meter.setAttribute('aria-valuenow', shownDb.toFixed(1));
    meter.setAttribute('aria-valuetext', `Audio level ${shownDb.toFixed(1)} dBFS`);
  }
  const now = nowMs();
  const limit = state.soundLimit;
  if (Number.isFinite(rawDb) && rawDb >= limit) {
    audio.belowSince = 0;
    if (!audio.aboveSince) audio.aboveSince = now;
    if (!audio.alert && now - audio.aboveSince >= 200) {
      setSoundAlert(true, now);
    }
  } else {
    audio.aboveSince = 0;
    if (audio.alert) {
      if (rawDb < limit - 3) {
        if (!audio.belowSince) audio.belowSince = now;
        if (now - audio.belowSince >= 600) {
          setSoundAlert(false, now);
          audio.belowSince = 0;
        }
      } else {
        audio.belowSince = 0;
      }
    } else {
      audio.belowSince = 0;
    }
  }
  if (audio.alert) {
    if (panel) panel.dataset.state = 'alert';
    setAudioStateText('alert', 'Sound above limit');
  } else if (shownDb <= -59.5) {
    if (panel) panel.dataset.state = 'silent';
    setAudioStateText('silent', 'Silent');
  } else {
    if (panel) panel.dataset.state = 'live';
    setAudioStateText('live', 'Below limit');
  }
}

/* Playback frame rate and telemetry */
function cancelFrameCounter() {
  const video = byId('stream-video');
  if (video && state.playback.rvfcHandle !== null && typeof video.cancelVideoFrameCallback === 'function') {
    try {
      video.cancelVideoFrameCallback(state.playback.rvfcHandle);
    } catch (err) {
      // ignore stale callback handles
    }
  }
  state.playback.rvfcHandle = null;
  state.playback.frames = 0;
  state.playback.windowStart = 0;
  state.playback.fps = null;
}

function startFrameCounter() {
  const video = byId('stream-video');
  if (!video || typeof video.requestVideoFrameCallback !== 'function') return;
  if (state.playback.rvfcHandle !== null) return;
  const onFrame = (now) => {
    if (!state.preview.active) {
      state.playback.rvfcHandle = null;
      return;
    }
    const playback = state.playback;
    playback.frames += 1;
    if (!playback.windowStart) playback.windowStart = now;
    const elapsed = now - playback.windowStart;
    if (elapsed >= 1000) {
      playback.fps = Math.round((playback.frames * 1000) / elapsed);
      playback.frames = 0;
      playback.windowStart = now;
    }
    playback.rvfcHandle = video.requestVideoFrameCallback(onFrame);
  };
  state.playback.rvfcHandle = video.requestVideoFrameCallback(onFrame);
}

function formatBitrate(bps) {
  if (typeof bps !== 'number' || !Number.isFinite(bps) || bps < 0) return null;
  if (bps >= 1e9) return `${(bps / 1e9).toFixed(1)} Gbps`;
  if (bps >= 1e6) {
    const mbps = bps / 1e6;
    return `${mbps >= 100 ? Math.round(mbps) : mbps.toFixed(1)} Mbps`;
  }
  if (bps >= 1e3) return `${Math.round(bps / 1e3)} kbps`;
  return `${Math.round(bps)} bps`;
}

function friendlyCodec(codec) {
  if (!codec) return '';
  const text = String(codec);
  const lower = text.toLowerCase();
  if (lower.includes('h264') || lower.includes('avc1') || lower.includes('avc')) return 'H264';
  if (lower.includes('h265') || lower.includes('hevc') || lower.includes('hvc1') || lower.includes('hev1')) {
    return 'HEVC';
  }
  if (lower.includes('av01') || lower.includes('av1')) return 'AV1';
  if (lower.includes('vp09') || lower.includes('vp9')) return 'VP9';
  if (lower.includes('vp8')) return 'VP8';
  return text.split('.')[0];
}

function setMetric(id, text, title) {
  const el = byId(id);
  if (!el) return;
  if (el.textContent !== text) el.textContent = text;
  const item = el.closest('.telemetry-item');
  if (item && title) {
    if (item.getAttribute('title') !== title) item.setAttribute('title', title);
    if (item.getAttribute('aria-label') !== title) item.setAttribute('aria-label', title);
  }
}

function updateTelemetry() {
  const active = state.preview.active;
  const video = byId('stream-video');
  const hls = state.preview.hls;
  const monitor = state.monitor || {};
  const monitorAvailable = Boolean(monitor.available);

  let latency = null;
  if (active) {
    if (hls && typeof hls.latency === 'number' && Number.isFinite(hls.latency) && hls.latency >= 0) {
      latency = hls.latency;
    } else if (video && video.seekable && video.seekable.length > 0) {
      const end = video.seekable.end(video.seekable.length - 1);
      if (Number.isFinite(end)) {
        const diff = end - video.currentTime;
        if (Number.isFinite(diff) && diff >= 0 && diff < 120) latency = diff;
      }
    }
  }
  const latencyText = latency === null ? '—' : `${latency >= 10 ? latency.toFixed(0) : latency.toFixed(1)}s`;
  setMetric(
    'metric-latency',
    latencyText,
    latency === null ? 'Playback latency unavailable' : `Playback latency ${latencyText} behind live`,
  );

  let playbackBps = null;
  if (active && hls) {
    if (
      typeof hls.bandwidthEstimate === 'number'
      && Number.isFinite(hls.bandwidthEstimate)
      && hls.bandwidthEstimate > 0
    ) {
      playbackBps = hls.bandwidthEstimate;
    } else if (Array.isArray(hls.levels) && hls.currentLevel >= 0) {
      const level = hls.levels[hls.currentLevel];
      if (level && typeof level.bitrate === 'number') playbackBps = level.bitrate;
    }
  }
  const playbackText = playbackBps ? formatBitrate(playbackBps) : '—';
  setMetric(
    'metric-playback',
    playbackText,
    playbackBps ? `Estimated playback throughput ${playbackText}` : 'Playback throughput unavailable',
  );

  let ingestText = 'N/A';
  let ingestTitle = monitor.error ? `MediaMTX monitor unavailable: ${monitor.error}` : 'MediaMTX monitor unavailable';
  if (monitorAvailable) {
    const ingest = formatBitrate(monitor.inbound_bps);
    ingestText = ingest || '—';
    ingestTitle = ingest
      ? `Camera ingest throughput ${ingest}`
      : (monitor.online ? 'Ingest rate unavailable' : 'Camera not publishing');
  }
  setMetric('metric-ingest', ingestText, ingestTitle);

  let viewersText = 'N/A';
  let viewersTitle = monitor.error ? `MediaMTX monitor unavailable: ${monitor.error}` : 'MediaMTX monitor unavailable';
  if (monitorAvailable) {
    const readers = Number.isFinite(monitor.readers) ? monitor.readers : 0;
    viewersText = String(readers);
    viewersTitle = `${readers} connected viewer${readers === 1 ? '' : 's'}`;
  }
  setMetric('metric-viewers', viewersText, viewersTitle);

  let fps = null;
  if (active) {
    if (typeof state.playback.fps === 'number' && state.playback.fps > 0) {
      fps = state.playback.fps;
    } else if (hls && Array.isArray(hls.levels) && hls.currentLevel >= 0) {
      const level = hls.levels[hls.currentLevel];
      if (level) {
        const attr = level.attrs && level.attrs['FRAME-RATE'] ? parseFloat(level.attrs['FRAME-RATE']) : NaN;
        if (Number.isFinite(attr) && attr > 0) fps = attr;
        else if (Number.isFinite(level.frameRate) && level.frameRate > 0) fps = level.frameRate;
      }
    }
  }
  const fpsText = fps === null ? '—' : `${Math.round(fps)} fps`;
  setMetric(
    'metric-fps',
    fpsText,
    fps === null ? 'Decoded frame rate unavailable' : `Decoded frame rate ${fpsText}`,
  );

  const monitorTracks = monitorAvailable && Array.isArray(monitor.tracks) ? monitor.tracks : [];
  const monitorVideoTrack = monitorTracks.find((track) => track && track.kind === 'video');
  let width = 0;
  let height = 0;
  let codec = '';
  if (active && video && video.videoWidth > 0) {
    width = video.videoWidth;
    height = video.videoHeight;
  } else if (monitorVideoTrack && monitorVideoTrack.width) {
    width = monitorVideoTrack.width;
    height = monitorVideoTrack.height || 0;
  } else if (active && hls && Array.isArray(hls.levels) && hls.currentLevel >= 0) {
    const level = hls.levels[hls.currentLevel];
    if (level) {
      width = level.width || 0;
      height = level.height || 0;
    }
  }
  if (monitorVideoTrack && monitorVideoTrack.codec) {
    codec = friendlyCodec(monitorVideoTrack.codec);
  } else if (active && hls && Array.isArray(hls.levels) && hls.currentLevel >= 0) {
    const level = hls.levels[hls.currentLevel];
    if (level) codec = friendlyCodec(level.videoCodec || (level.attrs && level.attrs['CODECS']) || '');
  }
  const videoValue = width && height ? `${width}×${height}` : (codec || '—');
  const audioCodecs = monitorTracks
    .filter((track) => track && track.kind === 'audio')
    .map((track) => friendlyCodec(track.codec))
    .filter(Boolean)
    .join(', ');
  const videoTitle = width && height
    ? `${codec || 'Video'} ${width}×${height}${audioCodecs ? `, audio ${audioCodecs}` : ''}${fps ? `, ${Math.round(fps)} fps` : ''}`
    : 'Video format unavailable';
  setMetric('metric-video', videoValue, videoTitle);
  const videoMetric = byId('metric-video');
  const videoItem = videoMetric ? videoMetric.closest('.telemetry-item') : null;
  const videoLabel = videoItem ? videoItem.querySelector('.telemetry-label') : null;
  if (videoLabel) {
    const labelText = codec || 'Video';
    if (videoLabel.textContent !== labelText) videoLabel.textContent = labelText;
  }

  let bufferText = '—';
  let bufferTitle = 'Playback buffer unavailable';
  if (active && video && video.buffered && video.buffered.length > 0) {
    const end = video.buffered.end(video.buffered.length - 1);
    const ahead = end - video.currentTime;
    if (Number.isFinite(ahead)) {
      const clamped = Math.max(0, ahead);
      bufferText = `${clamped.toFixed(1)}s`;
      bufferTitle = `Buffered ${bufferText} ahead`;
    }
  }
  setMetric('metric-buffer', bufferText, bufferTitle);

  let dropsText = '—';
  let dropsTitle = 'Playback quality unavailable';
  let dropsAlert = false;
  if (active && video) {
    let dropped = 0;
    let hasQuality = false;
    if (typeof video.getVideoPlaybackQuality === 'function') {
      const quality = video.getVideoPlaybackQuality();
      if (quality && Number.isFinite(quality.droppedVideoFrames)) {
        dropped = quality.droppedVideoFrames;
        hasQuality = true;
      }
    } else if (Number.isFinite(video.webkitDroppedFrameCount)) {
      dropped = video.webkitDroppedFrameCount;
      hasQuality = true;
    }
    const decodeErrors = monitorAvailable && Number.isFinite(monitor.inbound_frames_in_error)
      ? monitor.inbound_frames_in_error
      : 0;
    if (hasQuality || monitorAvailable) {
      dropsText = String(dropped);
      dropsTitle = `${dropped} dropped frame${dropped === 1 ? '' : 's'}${monitorAvailable ? `, ${decodeErrors} inbound frame error${decodeErrors === 1 ? '' : 's'}` : ''}`;
      dropsAlert = dropped > 0 || decodeErrors > 0;
    }
  }
  setMetric('metric-drops', dropsText, dropsTitle);
  const dropsEl = byId('metric-drops');
  if (dropsEl) dropsEl.classList.toggle('is-alert', dropsAlert);

  let sourceText = 'N/A';
  let sourceTitle = monitor.error ? `MediaMTX monitor unavailable: ${monitor.error}` : 'MediaMTX monitor unavailable';
  let sourceState = '';
  if (monitorAvailable) {
    if (monitor.online) {
      sourceText = monitor.source || 'online';
      sourceTitle = `Publisher source ${sourceText}`;
      sourceState = 'live';
    } else {
      sourceText = 'offline';
      sourceTitle = 'Publisher offline';
      sourceState = 'offline';
    }
  }
  setMetric('metric-source', sourceText, sourceTitle);
  const sourceItem = byId('metric-source-item');
  if (sourceItem) {
    sourceItem.classList.toggle('is-live', sourceState === 'live');
    sourceItem.classList.toggle('is-offline', sourceState === 'offline');
  }
}

function attemptVideoPlay() {
  const video = byId('stream-video');
  if (!video) return;
  resumeAudio();
  let promise;
  try {
    promise = video.play();
  } catch (err) {
    showPlayBlocked();
    return;
  }
  if (promise && typeof promise.then === 'function') {
    promise.then(() => {
      if (state.preview.active) resumeAudio();
    }).catch(() => {
      if (state.preview.active) showPlayBlocked();
    });
  }
}

function handlePlayPreview() {
  const video = byId('stream-video');
  if (!video) return;
  resumeAudio();
  setPlayButtonVisible(false);
  attemptVideoPlay();
}

function setPreviewBadge(text, kind) {
  const badge = byId('preview-badge');
  const shell = byId('monitor-shell');
  if (badge) {
    badge.textContent = text;
    badge.classList.remove('pill-muted', 'pill-live', 'pill-warn', 'pill-error');
    badge.classList.add(`pill-${kind}`);
  }
  if (shell) shell.classList.toggle('is-live', kind === 'live');
}

function destroyPreview() {
  const preview = state.preview;
  stopAudioMeter();
  cancelFrameCounter();
  resetAudioUI();
  suspendAudio();
  setPlayButtonVisible(false);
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
    video.controls = false;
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
  updateTelemetry();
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
  ensureAudioGraph();
  startAudioMeter();
  updateTelemetry();

  const Hls = window.Hls;
  if (Hls && typeof Hls.isSupported === 'function' && Hls.isSupported()) {
    preview.mode = 'hls';
    video.controls = false;
    try {
      const hls = new Hls({
        liveSyncDurationCount: 3,
        lowLatencyMode: false,
      });
      preview.hls = hls;
      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        if (state.preview.hls !== hls) return;
        attemptVideoPlay();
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
      video.controls = false;
      stopAudioMeter();
      resetAudioUI();
      cancelFrameCounter();
      setPreviewBadge('Error', 'error');
      showPreviewOverlay('Live preview failed to load', { error: true, link: true });
      updateTelemetry();
    }
    return;
  }

  if (typeof video.canPlayType === 'function' && video.canPlayType('application/vnd.apple.mpegurl')) {
    preview.mode = 'native';
    video.controls = false;
    video.src = HLS_URL;
    attemptVideoPlay();
    return;
  }

  preview.mode = 'unsupported';
  video.controls = false;
  stopAudioMeter();
  resetAudioUI();
  cancelFrameCounter();
  setAudioStateText('unavailable', 'Unavailable');
  setPreviewBadge('Unsupported', 'error');
  showPreviewOverlay('HLS preview is not supported in this browser', { error: true, link: true });
}

async function pollMonitor() {
  if (document.hidden) return;
  try {
    const data = await api('/api/monitor');
    if (data && typeof data === 'object') {
      state.monitor = data;
    } else {
      state.monitor = {
        available: false,
        online: false,
        error: 'invalid response',
        tracks: [],
        readers: 0,
        inbound_bps: null,
        outbound_bps: null,
      };
    }
  } catch (err) {
    state.monitor = {
      available: false,
      online: false,
      error: 'unavailable',
      tracks: [],
      readers: 0,
      inbound_bps: null,
      outbound_bps: null,
    };
  }
  updateTelemetry();
  if (state.preview.active) updateAudioMeter();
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
  setText('battery-value', battery >= 0 ? `${battery}%` : '—');

  const modeParts = [];
  if (cam.flatmode_name) modeParts.push(cam.flatmode_name);
  else if (typeof cam.flatmode === 'number' && cam.flatmode >= 0) modeParts.push(`flatmode ${cam.flatmode}`);
  if (cam.preset_group_name && !modeParts.includes(cam.preset_group_name)) modeParts.push(cam.preset_group_name);
  setText('mode-value', modeParts.length ? modeParts.join(' / ') : '—');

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

/* Settings */
function searchText(setting) {
  const label = setting.label != null ? setting.label : setting.value;
  return `${setting.name} ${setting.key} ${setting.id} ${label}`.toLowerCase();
}

function shortName(setting) {
  return SHORT_NAMES[setting.key] || setting.name;
}

function categoryGlance(category) {
  const keys = GLANCE_KEYS[category] || [];
  const parts = [];
  for (const key of keys) {
    const setting = state.settings.get(key);
    if (!setting) continue;
    const label = setting.label != null ? setting.label : setting.value;
    parts.push(`${shortName(setting)} ${label}`);
  }
  return parts.join(', ');
}

function updateCategoryGlances() {
  document.querySelectorAll('[data-category-glance]').forEach((el) => {
    el.textContent = categoryGlance(el.dataset.categoryGlance);
  });
}

function isOnOff(setting) {
  if (!setting.options || setting.options.length !== 2) return false;
  const labels = new Map(setting.options.map((opt) => [Number(opt.value), String(opt.label).toLowerCase()]));
  return labels.get(0) === 'off' && labels.get(1) === 'on';
}

function buildSelect(setting, row, status) {
  const shell = document.createElement('div');
  shell.className = 'select-shell';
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
  shell.append(select, makeIcon('i-chevron-down'));
  return { element: shell, control: select };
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
  return { element: wrapper, control: input };
}

function buildSettingRow(setting) {
  const row = document.createElement('div');
  row.className = 'setting-row';
  row.dataset.key = setting.key;
  row.dataset.search = searchText(setting);
  row.title = `${setting.key} (ID ${setting.id})`;

  const label = document.createElement('label');
  label.className = 'setting-name';
  label.htmlFor = `setting-${setting.key}`;
  label.textContent = setting.name;

  const controls = document.createElement('div');
  controls.className = 'setting-controls';
  const status = document.createElement('span');
  status.className = 'setting-status';
  status.setAttribute('aria-live', 'polite');

  const built = isOnOff(setting)
    ? buildToggle(setting, row, status)
    : buildSelect(setting, row, status);
  controls.append(built.element, status);
  row.append(label, controls);
  return row;
}

function filterSettings(query) {
  const q = String(query || '').trim().toLowerCase();
  state.filtering = Boolean(q);
  const root = byId('settings-root');
  if (!root) return;
  const categories = root.querySelectorAll('.category');
  let totalVisible = 0;
  for (const category of categories) {
    let visible = 0;
    const rows = category.querySelectorAll('.setting-row');
    for (const row of rows) {
      const match = !q || (row.dataset.search || '').includes(q);
      row.hidden = !match;
      if (match) visible += 1;
    }
    totalVisible += visible;
    category.hidden = visible === 0;
    const count = category.querySelector('.category-count');
    if (count) count.textContent = q ? `${visible}/${rows.length}` : String(rows.length);
  }
  for (const category of categories) {
    if (category.hidden) continue;
    if (q) {
      category.open = true;
    } else {
      category.open = state.categoryOpen.has(category.dataset.category)
        ? state.categoryOpen.get(category.dataset.category)
        : true;
    }
  }
  const empty = byId('settings-empty');
  if (empty) empty.hidden = !(q && totalVisible === 0);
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
    const items = grouped.get(category);
    const details = document.createElement('details');
    details.className = 'category';
    details.dataset.category = category;
    details.open = state.categoryOpen.has(category) ? state.categoryOpen.get(category) : true;
    details.addEventListener('toggle', () => {
      if (state.filtering) return;
      state.categoryOpen.set(category, details.open);
    });

    const summary = document.createElement('summary');
    summary.className = 'category-summary';
    const title = document.createElement('span');
    title.className = 'category-name';
    title.textContent = category;
    const glance = document.createElement('span');
    glance.className = 'category-glance';
    glance.dataset.categoryGlance = category;
    glance.textContent = categoryGlance(category);
    const count = document.createElement('span');
    count.className = 'category-count';
    count.textContent = String(items.length);
    const chevron = document.createElement('span');
    chevron.className = 'category-chevron';
    chevron.setAttribute('aria-hidden', 'true');
    chevron.appendChild(makeIcon('i-chevron-down'));
    summary.append(title, glance, count, chevron);

    const grid = document.createElement('div');
    grid.className = 'settings-grid';
    for (const setting of items) {
      grid.appendChild(buildSettingRow(setting));
    }
    details.append(summary, grid);
    root.appendChild(details);
  }

  const emptyNote = document.createElement('p');
  emptyNote.id = 'settings-empty';
  emptyNote.className = 'loading-note';
  emptyNote.textContent = 'No settings match this filter.';
  emptyNote.hidden = true;
  root.appendChild(emptyNote);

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

  filterSettings(ui.searchInput ? ui.searchInput.value : '');
}

async function saveSetting(setting, control, row, status, newValue) {
  const previous = setting.value;
  control.disabled = true;
  row.classList.remove('saved', 'error');
  status.className = 'setting-status saving';
  status.textContent = 'Saving';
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
    row.dataset.search = searchText(setting);
    updateCategoryGlances();
    status.className = 'setting-status saved';
    status.textContent = 'Saved';
    row.classList.add('saved');
    window.setTimeout(() => {
      if (status.textContent === 'Saved') {
        status.textContent = '';
        status.className = 'setting-status';
      }
    }, 1600);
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

/* Stream controls */
function setStreamBusy(busy) {
  state.streamBusy = busy;
  for (const id of ['start-button', 'stop-button', 'release-button', 'sleep-button', 'stream-options-button']) {
    const button = byId(id);
    if (button) button.disabled = busy;
  }
  const start = byId('start-button');
  if (start) start.setAttribute('aria-busy', String(busy));
}

function showResolvedUrl(url) {
  state.resolvedUrl = url || '';
  const strip = byId('resolved-url-strip');
  const value = byId('resolved-url');
  const copy = byId('copy-url-button');
  if (!strip || !value) return;
  value.textContent = state.resolvedUrl;
  value.title = state.resolvedUrl;
  if (copy) copy.disabled = !state.resolvedUrl;
  strip.hidden = !state.resolvedUrl;
}

async function handleCopyUrl() {
  if (!state.resolvedUrl) return;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(state.resolvedUrl);
    } else {
      const area = document.createElement('textarea');
      area.value = state.resolvedUrl;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      const copied = document.execCommand('copy');
      document.body.removeChild(area);
      if (!copied) throw new Error('copy failed');
    }
    showToast('Stream URL copied', 'success');
  } catch (err) {
    showToast('Could not copy stream URL', 'error');
  }
}

function setStreamOptionsOpen(open) {
  const panel = byId('start-form');
  const button = byId('stream-options-button');
  if (!panel) return;
  panel.hidden = !open;
  if (button) {
    button.setAttribute('aria-expanded', String(open));
    button.classList.toggle('is-active', open);
  }
  if (open) {
    const first = panel.querySelector('select, input');
    if (first) first.focus();
  }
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

  setStreamBusy(true);
  try {
    const data = await api('/api/stream/start', { method: 'POST', body: payload });
    if (data && data.camera) renderCamera(data.camera);
    if (data && data.url) showResolvedUrl(data.url);
    setStreamOptionsOpen(false);
    pollMonitor();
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
    await pollMonitor();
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
    await pollMonitor();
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
  if (ui.refreshButton) ui.refreshButton.disabled = true;
  try {
    await loadState();
  } finally {
    state.refreshBusy = false;
    if (ui.refreshButton) ui.refreshButton.disabled = false;
  }
}

function init() {
  initTheme();
  ui.refreshButton = byId('refresh-button');
  ui.streamOptionsButton = byId('stream-options-button');
  ui.copyUrlButton = byId('copy-url-button');
  ui.searchInput = byId('settings-search');
  setSoundLimit(loadSoundLimit(), false);
  resetAudioUI();
  updateAudioToggleButton();
  const soundSlider = byId('sound-limit');
  if (soundSlider) {
    soundSlider.addEventListener('input', () => setSoundLimit(soundSlider.value, true));
  }
  const audioToggle = byId('audio-toggle-button');
  if (audioToggle) audioToggle.addEventListener('click', handleAudioToggle);
  const playPreviewButton = byId('preview-play-button');
  if (playPreviewButton) playPreviewButton.addEventListener('click', handlePlayPreview);

  const video = byId('stream-video');
  if (video) {
    video.controls = false;
    video.muted = false;
    video.addEventListener('playing', () => {
      if (!state.preview.active) return;
      state.preview.recover = 0;
      video.controls = true;
      hidePreviewOverlay();
      setPreviewBadge('Live', 'live');
      resumeAudio();
      startAudioMeter();
      startFrameCounter();
      updateTelemetry();
    });
    video.addEventListener('play', () => {
      if (state.preview.active) resumeAudio();
    });
    video.addEventListener('click', () => {
      if (state.preview.active) resumeAudio();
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

  if (ui.streamOptionsButton) {
    ui.streamOptionsButton.addEventListener('click', () => {
      const panel = byId('start-form');
      if (!panel) return;
      setStreamOptionsOpen(panel.hidden);
    });
  }
  const closeOptions = byId('stream-options-close');
  if (closeOptions) {
    closeOptions.addEventListener('click', () => {
      setStreamOptionsOpen(false);
      if (ui.streamOptionsButton) ui.streamOptionsButton.focus();
    });
  }
  if (ui.copyUrlButton) ui.copyUrlButton.addEventListener('click', handleCopyUrl);
  if (ui.searchInput) {
    ui.searchInput.addEventListener('input', () => filterSettings(ui.searchInput.value));
  }
  document.addEventListener('keydown', (event) => {
    if (state.preview.active) resumeAudio();
    if (event.key !== 'Escape') return;
    const panel = byId('start-form');
    if (panel && !panel.hidden) {
      setStreamOptionsOpen(false);
      if (ui.streamOptionsButton) ui.streamOptionsButton.focus();
    }
  });
  document.addEventListener('pointerdown', () => {
    if (state.preview.active) resumeAudio();
  }, { capture: true });

  loadState();
  pollMonitor();
  updateTelemetry();
  window.setInterval(() => {
    pollStatus();
    pollMonitor();
  }, 2000);
  window.setInterval(() => {
    if (!document.hidden) updateTelemetry();
  }, 500);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      pollStatus();
      pollMonitor();
      updateTelemetry();
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
