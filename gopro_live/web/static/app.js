'use strict';

const CATEGORY_ORDER = ['Exposure & colour', 'Video'];
const LIVESTREAM_CAMERA_KEYS = ['stream-fps', 'stream-rec-res', 'stream-rec-fps', 'stream-gop', 'stream-idr'];
const HLS_URL = '/hls/live/gopro/index.m3u8';
const PROCESSED_HLS_URL = '/hls/live/processed/index.m3u8';
const THEME_KEY = 'gopro-theme';
const SOUND_LIMIT_KEY = 'gopro-sound-limit-db';
const DEFAULT_SOUND_LIMIT = -12;
const DENOISE_KEY = 'gopro-denoise';
const RUMBLE_KEY = 'gopro-rumble-hz';
const RUMBLE_AMOUNT_KEY = 'gopro-rumble-amount';
const SOUND_BAND_KEY = 'gopro-sound-band';
const SOUND_BAND_LOW_KEY = 'gopro-sound-band-low';
const SOUND_BAND_HIGH_KEY = 'gopro-sound-band-high';
const VIDEO_ROTATION_KEY = 'gopro-video-rotation';
const VIDEO_ROTATIONS = [0, 90, 180, 270];
const VIDEO_ZOOM_KEY = 'gopro-video-zoom';
const VIDEO_ZOOMS = ['fit', 'fill', 'stretch', 'zoom-150', 'zoom-200'];
const SETTING_DEFAULTS = {
  protune: 0,
  'low-light': 0,
  'iso-max': 0,
  'iso-min': 8,
  shutter: 0,
  ev: 4,
  wb: 0,
  color: 0,
  sharpness: 0,
  'anti-flicker': 0,
  resolution: 9,
  fps: 8,
  lens: 0,
  hypersmooth: 2,
  bitrate: 0,
  compression: 0,
  'stream-res': 9,
  'stream-fps': 8,
  'stream-rec-res': 9,
  'stream-rec-fps': 8,
  'stream-window': 7,
  'stream-gop': 0,
  'stream-idr': 0,
  'stream-bitrate': 4_000_000,
};
const CALIBRATION_KEY = 'gopro-noise-calibration';
const CALIBRATION_FRAMES = 25;
const CALIBRATION_INTERVAL_MS = 100;
const BAND_PRESETS = {
  full: { low: 20, high: 20000, short: 'Full range', label: 'Full range (20-20000 Hz)' },
  low: { low: 20, high: 250, short: 'Low', label: 'Low (20-250 Hz)' },
  mid: { low: 250, high: 2000, short: 'Mid', label: 'Mid (250-2000 Hz)' },
  high: { low: 2000, high: 20000, short: 'High', label: 'High (2000-20000 Hz)' },
};
const SVG_NS = 'http://www.w3.org/2000/svg';
const GLANCE_KEYS = {
  'Exposure & colour': ['protune', 'wb', 'ev'],
  Video: ['resolution', 'fps', 'lens'],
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
const CATEGORY_ICONS = {
  'Exposure & colour': 'i-sun',
  Video: 'i-video',
};
const PROGRESS_STEPS = {
  request: 0.05,
  state: 0.1,
  reset: 0.2,
  wifi: 0.35,
  video_mode: 0.45,
  configure: 0.55,
  ready: 0.75,
  shutter: 0.85,
  confirm: 0.95,
  done: 1,
  error: 1,
};
const FOCUSABLE_SELECTOR = [
  'button:not([disabled])',
  '[href]',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',');
const PAIR_LOG_LEVELS = ['info', 'ok', 'warn', 'error', 'print', 'tx', 'rx'];

const ui = {};
const mediaQuery = typeof window.matchMedia === 'function'
  ? window.matchMedia('(prefers-color-scheme: dark)')
  : null;

const state = {
  settings: new Map(),
  camera: null,
  streamBusy: false,
  streamStarting: false,
  connectionError: null,
  lastStreamError: null,
  pollErrorShown: false,
  statusPollInFlight: false,
  resolvedUrl: '',
  filtering: false,
  categoryOpen: new Map(),
  pendingSettings: new Map(),
  settingsSaving: false,
  audioExpanded: false,
  statsExpanded: false,
  settingsOpen: false,
  lastFocusBeforeDrawer: null,
  progress: {
    visible: false,
    running: false,
    data: null,
    localStartedAt: 0,
    pollTimer: null,
    tickTimer: null,
    pollInFlight: false,
    pollFailed: false,
    lastPayload: null,
    lastError: null,
    renderedKey: null,
  },
  preview: {
    active: false,
    playing: false,
    mode: null,
    hls: null,
    recover: 0,
  },
  soundLimit: DEFAULT_SOUND_LIMIT,
  denoiseAmount: 0,
  rumbleHz: 0,
  rumbleAmount: 50,
  audioProcessing: {
    available: false,
    enabled: false,
    timer: null,
    syncing: false,
  },
  soundBand: 'full',
  soundBandLow: 250,
  soundBandHigh: 2000,
  videoRotation: 0,
  videoZoom: 'fit',
  calibrationResult: null,
  calibration: {
    running: false,
    timer: null,
    frames: [],
    freqPowerSum: null,
    totalFrames: CALIBRATION_FRAMES,
    previousResult: null,
  },
  monitor: {
    available: false,
    online: false,
    error: 'monitor not configured',
    tracks: [],
    readers: 0,
    inbound_bps: null,
    outbound_bps: null,
  },
  adapters: {
    selected: null,
    adapters: [],
    busy: false,
  },
  pairing: {
    visible: true,
    status: 'idle',
    running: false,
    connected: false,
    everConnected: false,
    error: null,
    startedAt: null,
    finishedAt: null,
    elapsedMs: 0,
    events: [],
    pollInFlight: false,
    renderedKey: null,
    successToastShown: false,
    busy: false,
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
  highpass: null,
  rawAnalyser: null,
  rawGain: null,
  rawData: null,
  rawFreqData: null,
  analyser: null,
  gain: null,
  data: null,
  freqData: null,
  failed: false,
  unmuted: false,
  timer: null,
  smoothedDb: -60,
  alert: false,
  stateKey: '',
  aboveSince: 0,
  belowSince: 0,
  lastToastAt: 0,
  denoiseNode: null,
  denoiseParam: null,
  denoiseLoadPromise: null,
  denoiseReady: false,
  denoiseFailed: false,
};

const spectrum = {
  raf: null,
  palette: {
    bg: '#04090e',
    bar: '#5aa9ff',
    grid: 'rgba(255, 255, 255, 0.09)',
    label: 'rgba(234, 242, 248, 0.58)',
    band: 'rgba(242, 178, 74, 0.12)',
    bandEdge: '#f2b24a',
    alert: '#ff5b4f',
  },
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

const THEME_ORDER = ['light', 'dark', 'system'];
const THEME_ICONS = {
  light: 'i-sun',
  dark: 'i-moon',
  system: 'i-monitor',
};

function resolveTheme(pref) {
  if (pref === 'system') return mediaQuery && mediaQuery.matches ? 'dark' : 'light';
  return pref;
}

function nextTheme(pref) {
  const index = THEME_ORDER.indexOf(pref);
  return THEME_ORDER[(index + 1) % THEME_ORDER.length];
}

function updateThemeButton(pref) {
  const button = byId('theme-cycle-button');
  if (!button) return;
  const current = pref.charAt(0).toUpperCase() + pref.slice(1);
  const next = nextTheme(pref);
  const nextLabel = next.charAt(0).toUpperCase() + next.slice(1);
  const label = `Color theme: ${current}; switch to ${nextLabel}`;
  button.setAttribute('aria-label', label);
  button.setAttribute('title', label);
  button.dataset.themeCurrent = pref;
  const use = byId('theme-cycle-use');
  if (use) use.setAttribute('href', `#${THEME_ICONS[pref] || 'i-monitor'}`);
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
  updateThemeButton(normalized);
  onThemeChanged();
}

function onThemeChanged() {
  readSpectrumPalette();
  drawSpectrumFrame(state.preview.active);
}

function initTheme() {
  applyTheme(getStoredThemePref(), false);
  const cycleButton = byId('theme-cycle-button');
  if (cycleButton) {
    cycleButton.addEventListener('click', () => applyTheme(nextTheme(getStoredThemePref()), true));
  }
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
    let message = data && data.error ? String(data.error) : `Request failed (${response.status})`;
    if (message === 'internal error' || /^Request failed \(5\d\d\)$/.test(message)) {
      message = 'Camera connection failed. Check the host bridge and try again.';
    }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

function friendlyStreamError(message) {
  const text = String(message || '').trim();
  if (!text || text === 'internal error' || /^Request failed \(5\d\d\)$/.test(text)) {
    return 'Camera connection failed. Check the host bridge and try again.';
  }
  return text;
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

function showPlayBlocked() {
  state.preview.playing = false;
  showPreviewOverlay('Playback paused — press play in the toolbar to resume');
  setPreviewBadge('Paused', 'warn');
  updatePlayButton();
}

function streamIsLive() {
  const camera = state.camera || {};
  return Boolean(camera.livestream && camera.livestream.streaming);
}

function updatePlayButton() {
  const button = byId('start-button');
  if (!button) return;
  const live = streamIsLive();
  const playing = Boolean(state.preview.active && state.preview.playing);
  button.hidden = live && playing;
  let label = 'Start stream';
  if (live) label = 'Play live preview';
  else if (state.lastStreamError) label = 'Retry stream start';
  button.setAttribute('aria-label', label);
  button.setAttribute('title', label);
  updatePipButton();
}

function updateFullscreenButton() {
  const button = byId('fullscreen-button');
  if (!button) return;
  const active = Boolean(document.fullscreenElement);
  const label = active ? 'Exit fullscreen' : 'Enter fullscreen';
  button.setAttribute('aria-label', label);
  button.setAttribute('title', label);
  button.setAttribute('aria-pressed', String(active));
}

async function handleFullscreenToggle() {
  const target = byId('monitor-shell');
  if (!target) return;
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else if (typeof target.requestFullscreen === 'function') await target.requestFullscreen();
  } catch (err) {
    showToast('Fullscreen is not available', 'error');
  }
}

function updatePipButton() {
  const button = byId('pip-button');
  const video = byId('stream-video');
  if (!button) return;
  const active = Boolean(video && document.pictureInPictureElement === video);
  const label = active ? 'Exit picture-in-picture' : 'Picture-in-picture';
  button.setAttribute('aria-label', label);
  button.setAttribute('title', label);
  button.setAttribute('aria-pressed', String(active));
  button.disabled = !state.preview.active;
}

async function handlePipToggle() {
  const video = byId('stream-video');
  if (!video) return;
  try {
    if (document.pictureInPictureElement === video) await document.exitPictureInPicture();
    else if (typeof video.requestPictureInPicture === 'function') await video.requestPictureInPicture();
  } catch (err) {
    showToast('Picture-in-picture is not available', 'error');
  }
}

function initPlayerTools() {
  const video = byId('stream-video');
  const fullscreenButton = byId('fullscreen-button');
  const pipButton = byId('pip-button');
  if (fullscreenButton) {
    const monitor = byId('monitor-shell');
    const supported = Boolean(
      monitor && typeof monitor.requestFullscreen === 'function' && document.fullscreenEnabled !== false,
    );
    if (!supported) fullscreenButton.hidden = true;
    else fullscreenButton.addEventListener('click', handleFullscreenToggle);
  }
  document.addEventListener('fullscreenchange', updateFullscreenButton);
  updateFullscreenButton();
  if (pipButton) {
    const supported = Boolean(
      video && document.pictureInPictureEnabled && typeof video.requestPictureInPicture === 'function',
    );
    if (!supported) pipButton.hidden = true;
    else pipButton.addEventListener('click', handlePipToggle);
  }
  if (video) {
    video.addEventListener('enterpictureinpicture', updatePipButton);
    video.addEventListener('leavepictureinpicture', updatePipButton);
  }
  updatePipButton();
}

/* Slide-over settings and collapsed panels */
function setSettingsDrawer(open, returnFocus = true) {
  state.settingsOpen = Boolean(open);
  const drawer = byId('settings-drawer');
  const toggle = byId('settings-toggle-button');
  if (!drawer) return;
  if (state.settingsOpen) {
    state.lastFocusBeforeDrawer = document.activeElement;
    drawer.removeAttribute('inert');
    drawer.setAttribute('aria-hidden', 'false');
    document.body.classList.add('settings-open');
    if (toggle) toggle.setAttribute('aria-expanded', 'true');
    loadAdapters();
    window.setTimeout(() => {
      if (!state.settingsOpen) return;
      const search = byId('settings-search');
      if (search) search.focus();
      else {
        const first = drawer.querySelector(FOCUSABLE_SELECTOR);
        if (first) first.focus();
      }
    }, 40);
  } else {
    drawer.setAttribute('inert', '');
    drawer.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('settings-open');
    if (toggle) toggle.setAttribute('aria-expanded', 'false');
    if (returnFocus) {
      const previous = state.lastFocusBeforeDrawer;
      const target = previous && previous !== document.body && document.contains(previous)
        ? previous
        : toggle;
      if (target && typeof target.focus === 'function') target.focus();
    }
    state.lastFocusBeforeDrawer = null;
  }
}

function trapDrawerFocus(event) {
  if (!state.settingsOpen || event.key !== 'Tab') return;
  const drawer = byId('settings-drawer');
  if (!drawer) return;
  const nodes = Array.from(drawer.querySelectorAll(FOCUSABLE_SELECTOR)).filter(
    (el) => !el.disabled && el.getClientRects().length > 0,
  );
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

function setAudioExpanded(open) {
  const expanded = Boolean(open);
  if (expanded && state.statsExpanded) setStatsExpanded(false);
  state.audioExpanded = expanded;
  const panel = byId('audio-panel');
  const popover = byId('audio-popover');
  const body = byId('audio-body');
  const button = byId('audio-panel-toggle');
  const dockButton = byId('audio-panel-button');
  if (popover) popover.hidden = !state.audioExpanded;
  if (body) body.hidden = !state.audioExpanded;
  if (panel) panel.dataset.expanded = String(state.audioExpanded);
  if (button) {
    const label = state.audioExpanded ? 'Collapse audio controls' : 'Expand audio controls';
    button.setAttribute('aria-expanded', String(state.audioExpanded));
    button.setAttribute('aria-label', label);
    button.setAttribute('title', label);
  }
  if (dockButton) {
    const label = state.audioExpanded ? 'Hide audio controls' : 'Audio controls';
    dockButton.setAttribute('aria-expanded', String(state.audioExpanded));
    dockButton.setAttribute('aria-label', label);
    dockButton.setAttribute('title', label);
  }
  if (state.audioExpanded) {
    readSpectrumPalette();
    drawSpectrumFrame(state.preview.active);
    if (state.preview.active) startSpectrum();
  } else {
    stopSpectrum();
  }
}

function setStatsExpanded(open) {
  const expanded = Boolean(open);
  if (expanded && state.audioExpanded) setAudioExpanded(false);
  state.statsExpanded = expanded;
  const panel = byId('stats-panel');
  const popover = byId('stats-popover');
  const strip = byId('telemetry-strip');
  const button = byId('stats-toggle-button');
  const dockButton = byId('stats-panel-button');
  if (popover) popover.hidden = !state.statsExpanded;
  if (strip) strip.hidden = !state.statsExpanded;
  if (panel) panel.dataset.expanded = String(state.statsExpanded);
  if (button) {
    const label = state.statsExpanded ? 'Collapse stats' : 'Expand stats';
    button.setAttribute('aria-expanded', String(state.statsExpanded));
    button.setAttribute('aria-label', label);
    button.setAttribute('title', label);
  }
  if (dockButton) {
    const label = state.statsExpanded ? 'Hide stream stats' : 'Stream stats';
    dockButton.setAttribute('aria-expanded', String(state.statsExpanded));
    dockButton.setAttribute('aria-label', label);
    dockButton.setAttribute('title', label);
  }
}

function normalizeVideoRotation(value) {
  const degrees = Number(value);
  return VIDEO_ROTATIONS.includes(degrees) ? degrees : 0;
}

function loadVideoRotation() {
  try {
    return normalizeVideoRotation(localStorage.getItem(VIDEO_ROTATION_KEY));
  } catch (err) {
    return 0;
  }
}

function applyVideoRotation(value, persist) {
  const degrees = normalizeVideoRotation(value);
  state.videoRotation = degrees;
  const viewport = document.querySelector('.monitor-viewport');
  if (viewport) viewport.dataset.videoRotation = String(degrees);
  const select = byId('video-rotation');
  if (select && select.value !== String(degrees)) select.value = String(degrees);
  if (persist) {
    try {
      localStorage.setItem(VIDEO_ROTATION_KEY, String(degrees));
    } catch (err) {
      // ignore storage failures; rotation still applies for this session
    }
  }
}

function handleVideoRotationChange(event) {
  applyVideoRotation(event.target.value, true);
}

function normalizeVideoZoom(value) {
  return VIDEO_ZOOMS.includes(value) ? value : 'fit';
}

function loadVideoZoom() {
  try {
    return normalizeVideoZoom(localStorage.getItem(VIDEO_ZOOM_KEY));
  } catch (err) {
    return 'fit';
  }
}

function applyVideoZoom(value, persist) {
  const zoom = normalizeVideoZoom(value);
  state.videoZoom = zoom;
  const viewport = document.querySelector('.monitor-viewport');
  if (viewport) viewport.dataset.videoZoom = zoom;
  const select = byId('video-zoom');
  if (select && select.value !== zoom) select.value = zoom;
  if (persist) {
    try {
      localStorage.setItem(VIDEO_ZOOM_KEY, zoom);
    } catch (err) {
      // ignore storage failures; zoom still applies for this session
    }
  }
}

function handleVideoZoomChange(event) {
  applyVideoZoom(event.target.value, true);
}

/* Live audio metering */
function highpassFrequencyForAmount() {
  return 10;
}

function applyHighpassFrequency() {
  if (!audio.highpass || !audio.ctx) return;
  const target = highpassFrequencyForAmount(state.denoiseAmount);
  const param = audio.highpass.frequency;
  try {
    if (audio.ctx.state === 'running' && typeof param.setTargetAtTime === 'function') {
      param.setTargetAtTime(target, audio.ctx.currentTime, 0.03);
    } else {
      param.value = target;
    }
  } catch (err) {
    param.value = target;
  }
}

function ensureAudioGraph() {
  const video = byId('stream-video');
  if (!video) return null;
  if (audio.ctx && audio.analyser && audio.highpass && audio.rawAnalyser) {
    video.muted = false;
    applyHighpassFrequency();
    ensureDenoiseWorklet();
    return audio;
  }
  if (audio.failed) return null;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) {
    audio.failed = true;
    markDenoiseUnavailable('Audio unavailable');
    video.muted = !audio.unmuted;
    return null;
  }
  try {
    const ctx = new Ctx();
    const source = ctx.createMediaElementSource(video);
    const highpass = ctx.createBiquadFilter();
    highpass.type = 'highpass';
    highpass.Q.value = 0.707;
    highpass.frequency.value = highpassFrequencyForAmount(state.denoiseAmount);
    const rawAnalyser = ctx.createAnalyser();
    rawAnalyser.fftSize = 2048;
    rawAnalyser.smoothingTimeConstant = 0.3;
    const rawGain = ctx.createGain();
    rawGain.gain.value = 0;
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0.75;
    const gain = ctx.createGain();
    gain.gain.value = audio.unmuted ? 1 : 0;
    source.connect(rawAnalyser);
    rawAnalyser.connect(rawGain);
    rawGain.connect(ctx.destination);
    source.connect(highpass);
    highpass.connect(analyser);
    analyser.connect(gain);
    gain.connect(ctx.destination);
    audio.ctx = ctx;
    audio.source = source;
    audio.highpass = highpass;
    audio.rawAnalyser = rawAnalyser;
    audio.rawGain = rawGain;
    audio.analyser = analyser;
    audio.gain = gain;
    audio.data = new Float32Array(analyser.fftSize);
    audio.freqData = new Float32Array(analyser.frequencyBinCount);
    audio.rawData = new Float32Array(rawAnalyser.fftSize);
    audio.rawFreqData = new Float32Array(rawAnalyser.frequencyBinCount);
    video.muted = false;
    ensureDenoiseWorklet();
    return audio;
  } catch (err) {
    audio.failed = true;
    audio.ctx = null;
    audio.source = null;
    audio.highpass = null;
    audio.rawAnalyser = null;
    audio.rawGain = null;
    audio.analyser = null;
    audio.gain = null;
    audio.data = null;
    audio.freqData = null;
    audio.rawData = null;
    audio.rawFreqData = null;
    markDenoiseUnavailable('Audio unavailable');
    video.muted = !audio.unmuted;
    return null;
  }
}

function markDenoiseUnavailable() {
  audio.denoiseFailed = true;
  audio.denoiseReady = false;
}

function updateDenoiseUI() {
  const slider = byId('denoise-amount');
  const output = byId('denoise-value');
  const pct = Math.round(state.denoiseAmount * 100);
  if (slider) {
    slider.disabled = false;
    if (Number(slider.value) !== pct) slider.value = String(pct);
  }
  if (output) output.textContent = pct === 0 ? 'Off' : `${pct}%`;
}

function clampRumbleHz(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 0;
  const rounded = Math.round(number / 10) * 10;
  return Math.max(0, Math.min(300, rounded));
}

function loadRumbleHz() {
  try {
    const stored = localStorage.getItem(RUMBLE_KEY);
    if (stored !== null) return clampRumbleHz(stored);
  } catch (err) {
    // storage can be unavailable in private or restricted contexts
  }
  return 0;
}

function clampRumbleAmount(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 50;
  return Math.max(0, Math.min(100, Math.round(number)));
}

function loadRumbleAmount() {
  try {
    const stored = localStorage.getItem(RUMBLE_AMOUNT_KEY);
    if (stored !== null) return clampRumbleAmount(stored);
  } catch (err) {
    // storage can be unavailable in private or restricted contexts
  }
  return 50;
}

function updateRumbleUI() {
  const slider = byId('rumble-cutoff');
  const output = byId('rumble-cutoff-value');
  if (slider && Number(slider.value) !== state.rumbleHz) slider.value = String(state.rumbleHz);
  if (output) output.textContent = state.rumbleHz === 0 ? 'Off' : `${state.rumbleHz} Hz`;
  const amountSlider = byId('rumble-amount');
  const amountOutput = byId('rumble-amount-value');
  if (amountSlider && Number(amountSlider.value) !== state.rumbleAmount) {
    amountSlider.value = String(state.rumbleAmount);
  }
  if (amountOutput) amountOutput.textContent = state.rumbleAmount === 0 ? 'Off' : `${state.rumbleAmount}%`;
}

function setRumbleHz(value, persist, schedule = true) {
  state.rumbleHz = clampRumbleHz(value);
  updateRumbleUI();
  if (persist) {
    try {
      localStorage.setItem(RUMBLE_KEY, String(state.rumbleHz));
    } catch (err) {
      // ignore storage failures
    }
  }
  if (schedule) scheduleAudioProcessingSync();
}

function setRumbleAmount(value, persist, schedule = true) {
  state.rumbleAmount = clampRumbleAmount(value);
  updateRumbleUI();
  if (persist) {
    try {
      localStorage.setItem(RUMBLE_AMOUNT_KEY, String(state.rumbleAmount));
    } catch (err) {
      // ignore storage failures
    }
  }
  if (schedule) scheduleAudioProcessingSync();
}

function previewHlsUrl() {
  return state.audioProcessing.enabled ? PROCESSED_HLS_URL : HLS_URL;
}

async function loadAudioProcessing() {
  try {
    const data = await api('/api/audio-processing');
    if (!data || typeof data !== 'object') return;
    state.audioProcessing.available = data.available !== false;
    state.audioProcessing.enabled = Boolean(data.enabled);
    if (state.audioProcessing.available) {
      const localDenoise = Math.round(state.denoiseAmount * 100);
      const localRumble = state.rumbleHz;
      if (Number(data.denoise) || Number(data.rumble_hz)) {
        state.denoiseAmount = clampDenoiseAmount(Number(data.denoise) / 100);
        state.rumbleHz = clampRumbleHz(data.rumble_hz);
        state.rumbleAmount = clampRumbleAmount(data.rumble_amount != null ? data.rumble_amount : state.rumbleAmount);
        updateDenoiseUI();
        updateRumbleUI();
      } else if (localDenoise || localRumble) {
        scheduleAudioProcessingSync();
      }
    }
  } catch (err) {
    state.audioProcessing.available = false;
  }
}

function restartPreviewForAudioProcessing(wasEnabled, nowEnabled) {
  if (wasEnabled === nowEnabled || !state.preview.active) return;
  destroyPreview();
  window.setTimeout(() => {
    if (!state.preview.active && state.camera && state.camera.livestream && state.camera.livestream.streaming) {
      startPreview();
    }
  }, 1200);
}

async function syncAudioProcessing() {
  if (state.audioProcessing.syncing) return;
  state.audioProcessing.syncing = true;
  const denoise = Math.round(state.denoiseAmount * 100);
  const rumbleHz = state.rumbleHz;
  const wasEnabled = state.audioProcessing.enabled;
  try {
    const data = await api('/api/audio-processing', {
      method: 'POST',
      body: { denoise, rumble_hz: rumbleHz, rumble_amount: state.rumbleAmount },
    });
    if (data && typeof data === 'object') {
      state.audioProcessing.available = data.available !== false;
      state.audioProcessing.enabled = Boolean(data.enabled);
      const nowEnabled = state.audioProcessing.enabled;
      if (wasEnabled !== nowEnabled) restartPreviewForAudioProcessing(wasEnabled, nowEnabled);
    }
  } catch (err) {
    showToast(`Audio processing failed: ${err.message}`, 'error');
  } finally {
    state.audioProcessing.syncing = false;
    if (state.audioProcessing.timer === 'pending') {
      state.audioProcessing.timer = null;
      scheduleAudioProcessingSync();
    }
  }
}

function scheduleAudioProcessingSync() {
  if (!state.audioProcessing.available) return;
  if (state.audioProcessing.syncing) {
    state.audioProcessing.timer = 'pending';
    return;
  }
  if (state.audioProcessing.timer) window.clearTimeout(state.audioProcessing.timer);
  state.audioProcessing.timer = window.setTimeout(() => {
    state.audioProcessing.timer = null;
    syncAudioProcessing();
  }, 350);
}

function clampDenoiseAmount(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 0;
  return Math.max(0, Math.min(1, number));
}

function loadDenoiseAmount() {
  try {
    const stored = localStorage.getItem(DENOISE_KEY);
    if (stored !== null) {
      const number = Number(stored);
      if (Number.isFinite(number)) return clampDenoiseAmount(number > 1 ? number / 100 : number);
    }
  } catch (err) {
    // storage can be unavailable in private or restricted contexts
  }
  return 0;
}

function applyDenoiseParam() {
  applyHighpassFrequency();
  if (!audio.denoiseParam || !audio.ctx) return;
  const target = clampDenoiseAmount(state.denoiseAmount);
  const param = audio.denoiseParam;
  try {
    if (typeof param.cancelScheduledValues === 'function') param.cancelScheduledValues(audio.ctx.currentTime);
    if (typeof param.linearRampToValueAtTime === 'function') {
      param.linearRampToValueAtTime(target, audio.ctx.currentTime + 0.05);
    } else {
      param.value = target;
    }
  } catch (err) {
    param.value = target;
  }
}

function setDenoiseAmount(value, persist, schedule = true) {
  const amount = clampDenoiseAmount(value);
  state.denoiseAmount = amount;
  updateDenoiseUI();
  applyDenoiseParam();
  if (persist) {
    try {
      localStorage.setItem(DENOISE_KEY, String(Math.round(amount * 100)));
    } catch (err) {
      // ignore storage failures; denoise still applies for this session
    }
  }
  if (schedule) scheduleAudioProcessingSync();
}

function ensureDenoiseWorklet() {
  // Audio denoise is applied server-side to the HLS stream.
}

function resumeAudio() {
  if (typeof navigator !== 'undefined' && navigator.userActivation && !navigator.userActivation.hasBeenActive) {
    return;
  }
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

function clampBandFrequency(value, fallback) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.max(20, Math.min(20000, Math.round(number)));
}

function normalizeBandRange(low, high, anchor) {
  let lo = clampBandFrequency(low, 250);
  let hi = clampBandFrequency(high, 2000);
  lo = Math.max(20, Math.min(19999, lo));
  hi = Math.max(21, Math.min(20000, hi));
  if (lo >= hi) {
    if (anchor === 'low') hi = Math.min(20000, lo + 1);
    else lo = Math.max(20, hi - 1);
  }
  if (lo >= hi) {
    lo = 20;
    hi = 21;
  }
  return { low: lo, high: hi };
}

function currentBand() {
  if (state.soundBand === 'custom') {
    const range = normalizeBandRange(state.soundBandLow, state.soundBandHigh, 'high');
    return {
      key: 'custom',
      low: range.low,
      high: range.high,
      short: `${range.low}-${range.high} Hz`,
      label: `Custom (${range.low}-${range.high} Hz)`,
    };
  }
  const key = state.soundBand in BAND_PRESETS ? state.soundBand : 'full';
  const preset = BAND_PRESETS[key];
  return { key, low: preset.low, high: preset.high, short: preset.short, label: preset.label };
}

function loadSoundBandState() {
  let key = 'full';
  try {
    const stored = localStorage.getItem(SOUND_BAND_KEY);
    if (stored && (stored in BAND_PRESETS || stored === 'custom')) key = stored;
  } catch (err) {
    // storage can be unavailable in private or restricted contexts
  }
  let low = 250;
  let high = 2000;
  try {
    const storedLow = localStorage.getItem(SOUND_BAND_LOW_KEY);
    if (storedLow !== null) low = Number(storedLow);
    const storedHigh = localStorage.getItem(SOUND_BAND_HIGH_KEY);
    if (storedHigh !== null) high = Number(storedHigh);
  } catch (err) {
    // storage can be unavailable in private or restricted contexts
  }
  const range = normalizeBandRange(low, high, 'high');
  state.soundBand = key;
  state.soundBandLow = range.low;
  state.soundBandHigh = range.high;
}

function resetBandMeterState() {
  audio.smoothedDb = -60;
  audio.aboveSince = 0;
  audio.belowSince = 0;
}

function updateBandUI(forceInputs = false) {
  const band = currentBand();
  const select = byId('sound-band');
  if (select && select.value !== band.key) select.value = band.key;
  const custom = byId('sound-band-custom');
  if (custom) custom.hidden = band.key !== 'custom';
  const lowInput = byId('sound-band-low');
  const highInput = byId('sound-band-high');
  if (lowInput && (forceInputs || document.activeElement !== lowInput)) lowInput.value = String(state.soundBandLow);
  if (highInput && (forceInputs || document.activeElement !== highInput)) highInput.value = String(state.soundBandHigh);
  const badge = byId('audio-band-badge');
  if (badge) {
    badge.textContent = band.short;
    badge.title = `Sound limit band: ${band.label}`;
    badge.setAttribute('aria-label', `Active sound limit band ${band.label}`);
    badge.classList.toggle('is-band-limited', band.key !== 'full');
  }
}

function setSoundBand(key, persist) {
  const normalized = key in BAND_PRESETS || key === 'custom' ? key : 'full';
  state.soundBand = normalized;
  resetBandMeterState();
  updateBandUI(true);
  if (persist) {
    try {
      localStorage.setItem(SOUND_BAND_KEY, normalized);
      if (normalized === 'custom') {
        localStorage.setItem(SOUND_BAND_LOW_KEY, String(state.soundBandLow));
        localStorage.setItem(SOUND_BAND_HIGH_KEY, String(state.soundBandHigh));
      }
    } catch (err) {
      // ignore storage failures
    }
  }
  drawSpectrumFrame(state.preview.active);
}

function setSoundBandRange(low, high, persist, anchor = 'high') {
  const range = normalizeBandRange(low, high, anchor);
  state.soundBandLow = range.low;
  state.soundBandHigh = range.high;
  resetBandMeterState();
  updateBandUI(true);
  if (persist) {
    try {
      localStorage.setItem(SOUND_BAND_LOW_KEY, String(range.low));
      localStorage.setItem(SOUND_BAND_HIGH_KEY, String(range.high));
    } catch (err) {
      // ignore storage failures
    }
  }
  drawSpectrumFrame(state.preview.active);
}

function computeBandLevelDb(meanSquare, freqs, sampleRate, fftSize, lowHz, highHz, fullRange) {
  const fullDb = meanSquare > 0 ? 10 * Math.log10(meanSquare) : -Infinity;
  if (fullRange) return fullDb;
  if (!freqs || !freqs.length || !sampleRate || !fftSize) return fullDb;
  const nyquist = sampleRate / 2;
  const lo = Math.max(0, lowHz);
  const hi = Math.min(highHz, nyquist);
  if (hi <= lo) return -Infinity;
  let total = 0;
  let band = 0;
  for (let i = 1; i < freqs.length; i += 1) {
    const db = freqs[i];
    if (!Number.isFinite(db)) continue;
    const power = Math.pow(10, db / 10);
    if (!(power > 0)) continue;
    total += power;
    const freq = (i * sampleRate) / fftSize;
    if (freq >= lo && freq <= hi) band += power;
  }
  if (!(total > 0)) return fullDb;
  const scaled = meanSquare > 0 ? meanSquare * (band / total) : 0;
  return scaled > 0 ? 10 * Math.log10(scaled) : -Infinity;
}

/* Background calibration */
function medianValue(values) {
  if (!values || !values.length) return -90;
  const sorted = values.slice().sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  if (sorted.length % 2 === 1) return sorted[middle];
  return (sorted[middle - 1] + sorted[middle]) / 2;
}

function percentileValue(values, percentile) {
  if (!values || !values.length) return -90;
  const sorted = values.slice().sort((a, b) => a - b);
  const clampedPercentile = Math.max(0, Math.min(100, Number(percentile) || 0));
  const rank = (clampedPercentile / 100) * (sorted.length - 1);
  const lower = Math.floor(rank);
  const upper = Math.ceil(rank);
  if (lower === upper) return sorted[lower];
  const weight = rank - lower;
  return sorted[lower] * (1 - weight) + sorted[upper] * weight;
}

function gateAmountFromThreshold(thresholdDb) {
  const value = ((Number(thresholdDb) + 55) / 15) * 100;
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(100, Math.round(value)));
}

function computeCalibration(frames, shares = {}) {
  const rmsValues = frames.map((frame) => frame.rmsDb).filter(Number.isFinite);
  const peakValues = frames.map((frame) => frame.peakDb).filter(Number.isFinite);
  if (!rmsValues.length) return null;
  const floorDb = Math.round(medianValue(rmsValues) * 10) / 10;
  const p95Peak = percentileValue(peakValues, 95);
  const gateThresholdDb = Math.round(Math.max(-55, Math.min(-40, p95Peak + 2)) * 10) / 10;
  const gateAmount = gateAmountFromThreshold(gateThresholdDb);
  const limitDb = clampSoundLimit(floorDb + 10);
  const p10 = percentileValue(rmsValues, 10);
  const p90 = percentileValue(rmsValues, 90);
  const spreadDb = Math.round((p90 - p10) * 10) / 10;
  const noisy = spreadDb > 12;
  const lowShare = Math.max(0, Math.min(100, Math.round(Number(shares.lowShare) || 0)));
  const midShare = Math.max(0, Math.min(100, Math.round(Number(shares.midShare) || 0)));
  const highShare = Math.max(0, Math.min(100, Math.round(Number(shares.highShare) || 0)));
  return {
    floorDb,
    peakP95Db: Math.round(p95Peak * 10) / 10,
    gateThresholdDb,
    gateAmount,
    limitDb,
    lowShare,
    humLowShare: lowShare,
    midShare,
    highShare,
    spreadDb,
    noisy,
    sampledFrames: frames.length,
    at: Date.now(),
  };
}

function formatCalibrationSummary(result) {
  if (!result) return 'Calibrate in a quiet moment to tune the 120 Hz hum filter, gate and limit.';
  const lowShare = Number.isFinite(result.humLowShare) ? result.humLowShare : (result.lowShare || 0);
  let text = `Noise floor ${Number(result.floorDb).toFixed(1)} dBFS, hum ${lowShare}% <120 Hz, `
    + `gate ${result.gateAmount}%, limit ${result.limitDb} dBFS`;
  if (result.noisy) text += ' — varied sample, retry while quiet';
  return text;
}

function updateCalibrationResult(result) {
  const el = byId('audio-calibration-result');
  if (!el) return;
  el.classList.remove('is-sampling');
  el.classList.toggle('is-warn', Boolean(result && result.noisy));
  el.textContent = formatCalibrationSummary(result);
  if (result && Number.isFinite(Number(result.at))) {
    el.title = `Last calibrated ${new Date(Number(result.at)).toLocaleString()}`;
  } else {
    el.title = '';
  }
}

function loadCalibrationResult() {
  try {
    const raw = localStorage.getItem(CALIBRATION_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (!data || typeof data !== 'object') return null;
    const floorDb = Number(data.floorDb);
    if (!Number.isFinite(floorDb)) return null;
    const lowShare = Number(data.humLowShare ?? data.lowShare ?? 0);
    const gateAmount = Number(data.gateAmount ?? 0);
    const limitDb = Number(data.limitDb);
    if (!Number.isFinite(lowShare) || !Number.isFinite(gateAmount) || !Number.isFinite(limitDb)) return null;
    return {
      ...data,
      floorDb,
      humLowShare: Math.max(0, Math.min(100, Math.round(lowShare))),
      lowShare: Math.max(0, Math.min(100, Math.round(Number(data.lowShare ?? lowShare)))),
      gateAmount: Math.max(0, Math.min(100, Math.round(gateAmount))),
      gateThresholdDb: Number.isFinite(Number(data.gateThresholdDb)) ? Number(data.gateThresholdDb) : -40,
      limitDb: clampSoundLimit(limitDb),
      sampledFrames: Number.isFinite(Number(data.sampledFrames)) ? Number(data.sampledFrames) : CALIBRATION_FRAMES,
      noisy: Boolean(data.noisy),
      at: Number.isFinite(Number(data.at)) ? Number(data.at) : Date.now(),
    };
  } catch (err) {
    return null;
  }
}

function saveCalibrationResult(result) {
  try {
    localStorage.setItem(CALIBRATION_KEY, JSON.stringify(result));
  } catch (err) {
    // ignore storage failures
  }
}

function applyCalibrationResult(result) {
  state.calibrationResult = result;
  setDenoiseAmount(result.gateAmount / 100, true);
  setSoundBand('full', true);
  setSoundLimit(result.limitDb, true);
  saveCalibrationResult(result);
  updateCalibrationResult(result);
}

function setCalibrationSampling(running, remainingSeconds) {
  state.calibration.running = running;
  const button = byId('audio-calibrate-button');
  const label = byId('audio-calibrate-label');
  const resultEl = byId('audio-calibration-result');
  if (button) {
    button.disabled = running;
    button.classList.toggle('is-sampling', running);
  }
  if (label) {
    label.textContent = running ? `Sampling ${Math.max(0, remainingSeconds).toFixed(1)}s` : 'Calibrate';
  }
  if (resultEl) {
    resultEl.classList.toggle('is-sampling', running);
    if (running) {
      resultEl.classList.remove('is-warn');
      resultEl.textContent = `Sampling background for ${Math.max(0, remainingSeconds).toFixed(1)} s — keep the room quiet`;
    }
  }
}

function cancelCalibration(notify = false) {
  if (state.calibration.timer !== null) {
    window.clearInterval(state.calibration.timer);
    state.calibration.timer = null;
  }
  const wasRunning = state.calibration.running;
  state.calibration.running = false;
  state.calibration.frames = [];
  state.calibration.freqPowerSum = null;
  setCalibrationSampling(false, 0);
  updateCalibrationResult(state.calibrationResult);
  if (wasRunning && notify) showToast('Calibration cancelled because preview audio stopped.', 'error');
}

function sampleCalibrationFrame() {
  const analyser = audio.rawAnalyser;
  const data = audio.rawData;
  const freq = audio.rawFreqData;
  if (!analyser || !data || !freq) return;
  analyser.getFloatTimeDomainData(data);
  analyser.getFloatFrequencyData(freq);
  let sum = 0;
  let peak = 0;
  for (let i = 0; i < data.length; i += 1) {
    const sample = data[i];
    sum += sample * sample;
    const magnitude = Math.abs(sample);
    if (magnitude > peak) peak = magnitude;
  }
  const rms = Math.sqrt(sum / data.length);
  const rmsDb = rms > 1e-9 ? Math.max(-90, Math.min(0, 20 * Math.log10(rms))) : -90;
  const peakDb = peak > 1e-9 ? Math.max(-90, Math.min(0, 20 * Math.log10(peak))) : -90;
  state.calibration.frames.push({ rmsDb, peakDb });
  const powers = state.calibration.freqPowerSum;
  if (powers) {
    for (let i = 1; i < freq.length; i += 1) {
      const db = freq[i];
      if (!Number.isFinite(db)) continue;
      const power = Math.pow(10, db / 10);
      if (power > 0) powers[i] += power;
    }
  }
}

function computeCalibrationBandShares() {
  const powers = state.calibration.freqPowerSum;
  if (!powers || !audio.ctx || !audio.rawAnalyser) return { lowShare: 0, midShare: 0, highShare: 0 };
  const sampleRate = audio.ctx.sampleRate || 48000;
  const fftSize = audio.rawAnalyser.fftSize || 2048;
  let total = 0;
  let low = 0;
  let mid = 0;
  let high = 0;
  for (let i = 1; i < powers.length; i += 1) {
    const power = powers[i];
    if (!(power > 0)) continue;
    const frequency = (i * sampleRate) / fftSize;
    if (frequency < 20 || frequency > 20000) continue;
    total += power;
    if (frequency < 120) low += power;
    else if (frequency >= 250 && frequency <= 2000) mid += power;
    else if (frequency >= 2000 && frequency <= 20000) high += power;
  }
  if (!(total > 0)) return { lowShare: 0, midShare: 0, highShare: 0 };
  return {
    lowShare: Math.round((low / total) * 100),
    midShare: Math.round((mid / total) * 100),
    highShare: Math.round((high / total) * 100),
  };
}

function finishCalibration() {
  if (state.calibration.timer !== null) {
    window.clearInterval(state.calibration.timer);
    state.calibration.timer = null;
  }
  state.calibration.running = false;
  const frames = state.calibration.frames;
  setCalibrationSampling(false, 0);
  if (!frames.length) {
    updateCalibrationResult(state.calibrationResult);
    showToast('No audio samples captured. Try calibrating again.', 'error');
    return;
  }
  const shares = computeCalibrationBandShares();
  const result = computeCalibration(frames, shares);
  if (!result) {
    updateCalibrationResult(state.calibrationResult);
    showToast('Could not compute a calibration from the captured audio.', 'error');
    return;
  }
  applyCalibrationResult(result);
  if (result.noisy) {
    showToast(
      `Background varied during capture — calibrated with caution; retry while quiet (floor ${result.floorDb.toFixed(1)} dBFS)`,
      'error',
    );
  } else {
    showToast(
      `Calibrated: floor ${result.floorDb.toFixed(1)} dBFS, gate ${result.gateAmount}%, limit ${result.limitDb} dBFS`,
      'success',
    );
  }
  updateAudioMeter();
}

function handleCalibrationClick() {
  if (state.calibration.running) return;
  const video = byId('stream-video');
  const graph = ensureAudioGraph();
  if (
    !state.preview.active
    || !graph
    || !audio.rawAnalyser
    || !audio.ctx
    || audio.ctx.state !== 'running'
    || (video && video.paused)
    || monitorAudioAvailability() === false
  ) {
    showToast('Preview audio is not active. Start the preview first, then calibrate.', 'error');
    return;
  }
  state.calibration.frames = [];
  state.calibration.freqPowerSum = new Float64Array(audio.rawAnalyser.frequencyBinCount);
  state.calibration.running = true;
  const total = CALIBRATION_FRAMES;
  let samples = 0;
  setCalibrationSampling(true, (total * CALIBRATION_INTERVAL_MS) / 1000);
  state.calibration.timer = window.setInterval(() => {
    if (
      !state.preview.active
      || !audio.rawAnalyser
      || !audio.rawData
      || !audio.rawFreqData
      || !audio.ctx
      || audio.ctx.state !== 'running'
    ) {
      cancelCalibration(true);
      return;
    }
    sampleCalibrationFrame();
    samples += 1;
    const remaining = Math.max(0, ((total - samples) * CALIBRATION_INTERVAL_MS) / 1000);
    if (remaining <= 0) finishCalibration();
    else setCalibrationSampling(true, remaining);
  }, CALIBRATION_INTERVAL_MS);
}

function readSpectrumPalette() {
  if (typeof window.getComputedStyle !== 'function') return;
  const styles = window.getComputedStyle(document.documentElement);
  const read = (name, fallback) => {
    const value = styles.getPropertyValue(name);
    return value && value.trim() ? value.trim() : fallback;
  };
  spectrum.palette = {
    bg: read('--spectrum-bg', '#04090e'),
    bar: read('--spectrum-bar', '#5aa9ff'),
    grid: read('--spectrum-grid', 'rgba(255, 255, 255, 0.09)'),
    label: read('--spectrum-label', 'rgba(234, 242, 248, 0.58)'),
    band: read('--spectrum-band', 'rgba(242, 178, 74, 0.12)'),
    bandEdge: read('--spectrum-band-edge', '#f2b24a'),
    alert: read('--spectrum-alert', '#ff5b4f'),
  };
}

function frequencyToX(freq, width) {
  const minF = 30;
  const maxF = 20000;
  const clamped = Math.max(minF, Math.min(maxF, freq));
  const ratio = Math.log(clamped / minF) / Math.log(maxF / minF);
  return ratio * width;
}

function ensureSpectrumCanvasSize() {
  const canvas = byId('spectrum-canvas');
  if (!canvas) return null;
  const context = canvas.getContext('2d');
  if (!context) return null;
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(1, Math.round(rect.width));
  const height = Math.max(1, Math.round(rect.height || 92));
  const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
  const pixelWidth = Math.round(width * dpr);
  const pixelHeight = Math.round(height * dpr);
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth;
    canvas.height = pixelHeight;
  }
  context.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { canvas, context, width, height };
}

function drawSpectrumFrame(live) {
  if (!state.audioExpanded) return;
  const sized = ensureSpectrumCanvasSize();
  if (!sized) return;
  const { context, width, height } = sized;
  const palette = spectrum.palette;
  context.clearRect(0, 0, width, height);
  context.fillStyle = palette.bg;
  context.fillRect(0, 0, width, height);

  const padTop = 6;
  const padBottom = 14;
  const plotHeight = Math.max(1, height - padTop - padBottom);
  const plotBottom = height - padBottom;
  const band = currentBand();
  const xLow = frequencyToX(band.low, width);
  const xHigh = frequencyToX(band.high, width);

  context.fillStyle = palette.band;
  context.fillRect(xLow, 0, Math.max(0, xHigh - xLow), plotBottom);

  context.strokeStyle = palette.grid;
  context.lineWidth = 1;
  context.beginPath();
  for (const fraction of [0.33, 0.66]) {
    const y = Math.round(padTop + plotHeight * fraction) + 0.5;
    context.moveTo(0, y);
    context.lineTo(width, y);
  }
  context.stroke();

  context.font = '10px Barlow, sans-serif';
  context.textBaseline = 'bottom';
  context.fillStyle = palette.label;
  const gridFreqs = [
    { freq: 100, label: '100 Hz', align: 'left', offset: 3 },
    { freq: 1000, label: '1 kHz', align: 'center', offset: 0 },
    { freq: 10000, label: '10 kHz', align: 'right', offset: -3 },
  ];
  context.strokeStyle = palette.grid;
  for (const item of gridFreqs) {
    const x = Math.round(frequencyToX(item.freq, width)) + 0.5;
    context.beginPath();
    context.moveTo(x, 0);
    context.lineTo(x, plotBottom);
    context.stroke();
    context.textAlign = item.align;
    context.fillText(item.label, x + item.offset, height - 2);
  }

  if (band.key !== 'full') {
    context.strokeStyle = palette.bandEdge;
    context.beginPath();
    const leftX = Math.round(xLow) + 0.5;
    const rightX = Math.round(xHigh) - 0.5;
    context.moveTo(leftX, 0);
    context.lineTo(leftX, plotBottom);
    context.moveTo(rightX, 0);
    context.lineTo(rightX, plotBottom);
    context.stroke();
  }

  const analyser = audio.analyser;
  if (!live || !analyser || audio.ctx?.state !== 'running') return;
  if (!audio.freqData || audio.freqData.length !== analyser.frequencyBinCount) {
    audio.freqData = new Float32Array(analyser.frequencyBinCount);
  }
  const freqs = audio.freqData;
  analyser.getFloatFrequencyData(freqs);
  const minDb = Number.isFinite(analyser.minDecibels) ? analyser.minDecibels : -100;
  const maxDb = Number.isFinite(analyser.maxDecibels) ? analyser.maxDecibels : -30;
  const rangeDb = Math.max(1, maxDb - minDb);
  const sampleRate = Number.isFinite(audio.ctx.sampleRate) ? audio.ctx.sampleRate : 48000;
  const fftSize = analyser.fftSize || 2048;
  const binHz = sampleRate / fftSize;
  const bins = freqs.length;
  const barCount = Math.max(24, Math.min(72, Math.floor(width / 5)));
  const slotWidth = width / barCount;
  const gap = 1;
  const barWidth = Math.max(1, slotWidth - gap);
  context.fillStyle = audio.alert ? palette.alert : palette.bar;
  for (let bar = 0; bar < barCount; bar += 1) {
    const f0 = 30 * Math.pow(20000 / 30, bar / barCount);
    const f1 = 30 * Math.pow(20000 / 30, (bar + 1) / barCount);
    const i0 = Math.max(1, Math.floor(f0 / binHz));
    const i1 = Math.min(bins, Math.max(i0 + 1, Math.ceil(f1 / binHz)));
    if (i0 >= bins) break;
    let maxDbValue = -Infinity;
    for (let i = i0; i < i1; i += 1) {
      const value = freqs[i];
      if (Number.isFinite(value) && value > maxDbValue) maxDbValue = value;
    }
    if (!Number.isFinite(maxDbValue)) continue;
    let norm = (maxDbValue - minDb) / rangeDb;
    norm = Math.max(0, Math.min(1, norm));
    if (norm <= 0) continue;
    const barHeight = Math.max(1, Math.pow(norm, 0.85) * plotHeight);
    const x = bar * slotWidth + gap / 2;
    const y = plotBottom - barHeight;
    context.fillRect(x, y, barWidth, barHeight);
  }
}

function startSpectrum() {
  if (spectrum.raf !== null || !state.audioExpanded) return;
  const tick = () => {
    spectrum.raf = null;
    if (!state.preview.active || !state.audioExpanded || document.hidden) return;
    drawSpectrumFrame(true);
    spectrum.raf = window.requestAnimationFrame(tick);
  };
  spectrum.raf = window.requestAnimationFrame(tick);
}

function stopSpectrum() {
  if (spectrum.raf !== null) {
    window.cancelAnimationFrame(spectrum.raf);
    spectrum.raf = null;
  }
  if (state.audioExpanded) drawSpectrumFrame(false);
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
  if (!audio.freqData || audio.freqData.length !== audio.analyser.frequencyBinCount) {
    audio.freqData = new Float32Array(audio.analyser.frequencyBinCount);
  }
  audio.analyser.getFloatTimeDomainData(audio.data);
  audio.analyser.getFloatFrequencyData(audio.freqData);
  let sum = 0;
  for (let i = 0; i < audio.data.length; i += 1) {
    const sample = audio.data[i];
    sum += sample * sample;
  }
  const meanSquare = sum / audio.data.length;
  const band = currentBand();
  const rawDb = computeBandLevelDb(
    meanSquare,
    audio.freqData,
    audio.ctx.sampleRate,
    audio.analyser.fftSize,
    band.low,
    band.high,
    band.key === 'full',
  );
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
    meter.setAttribute('aria-valuetext', `Audio level ${shownDb.toFixed(1)} dBFS, ${band.label}`);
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
  const summaryParts = [];
  if (latencyText !== '—') summaryParts.push(`Latency ${latencyText}`);
  if (playbackText !== '—') summaryParts.push(`Down ${playbackText}`);
  setText('stats-summary-text', summaryParts.join(', '));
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
  if (state.streamBusy) return;
  const video = byId('stream-video');
  if (streamIsLive()) {
    if (!state.preview.active) {
      startPreview();
      return;
    }
    if (!video) return;
    resumeAudio();
    attemptVideoPlay();
    return;
  }
  startStreamFromUi();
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
  cancelCalibration();
  stopAudioMeter();
  cancelFrameCounter();
  resetAudioUI();
  suspendAudio();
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
  preview.playing = false;
  preview.mode = null;
  preview.recover = 0;
  stopSpectrum();
  updatePlayButton();
  updateTelemetry();
}

function handleHlsFatalError(hls, data) {
  const preview = state.preview;
  const Hls = window.Hls;
  const errorTypes = (Hls && Hls.ErrorTypes) || {};
  if (data && data.type === errorTypes.MEDIA_ERROR && preview.recover < 2) {
    preview.recover += 1;
    showPreviewOverlay('Recovering live preview…', { play: false });
    setPreviewBadge('Connecting…', 'warn');
    hls.recoverMediaError();
    return;
  }
  if (data && data.type === errorTypes.NETWORK_ERROR && preview.recover < 6) {
    preview.recover += 1;
    showPreviewOverlay('Reconnecting to live preview…', { play: false });
    setPreviewBadge('Connecting…', 'warn');
    window.setTimeout(() => {
      if (state.preview.hls !== hls) return;
      try {
        hls.loadSource(previewHlsUrl());
        hls.startLoad();
      } catch (err) {
        // let the next error trigger another retry
      }
    }, 800);
    return;
  }
  const detail = data && data.details ? ` (${data.details})` : '';
  showPreviewOverlay(`Live preview failed to load${detail}`, { error: true, link: true, play: false });
  state.preview.playing = false;
  setPreviewBadge('Error', 'error');
  updatePlayButton();
}

function startPreview() {
  const preview = state.preview;
  if (preview.active) return;
  const video = byId('stream-video');
  if (!video) return;
  preview.active = true;
  preview.playing = false;
  preview.mode = null;
  preview.hls = null;
  preview.recover = 0;
  setPreviewBadge('Connecting…', 'warn');
  showPreviewOverlay('Connecting to live preview…', { play: false });
  updatePlayButton();
  ensureAudioGraph();
  startAudioMeter();
  startSpectrum();
  updateTelemetry();

  const Hls = window.Hls;
  if (Hls && typeof Hls.isSupported === 'function' && Hls.isSupported()) {
    preview.mode = 'hls';
    try {
      const hls = new Hls({
        lowLatencyMode: true,
        maxLiveSyncPlaybackRate: 1.5,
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
      hls.loadSource(previewHlsUrl());
      hls.attachMedia(video);
    } catch (err) {
      preview.active = false;
      preview.playing = false;
      preview.hls = null;
      preview.mode = null;
      stopAudioMeter();
      resetAudioUI();
      cancelFrameCounter();
      stopSpectrum();
      setPreviewBadge('Error', 'error');
      showPreviewOverlay('Live preview failed to load', { error: true, link: true, play: false });
      updatePlayButton();
      updateTelemetry();
    }
    return;
  }

  if (typeof video.canPlayType === 'function' && video.canPlayType('application/vnd.apple.mpegurl')) {
    preview.mode = 'native';
    video.src = HLS_URL;
    attemptVideoPlay();
    return;
  }

  preview.mode = 'unsupported';
  preview.active = false;
  preview.playing = false;
  stopAudioMeter();
  resetAudioUI();
  cancelFrameCounter();
  stopSpectrum();
  setAudioStateText('unavailable', 'Unavailable');
  setPreviewBadge('Unsupported', 'error');
  showPreviewOverlay('HLS preview is not supported in this browser', { error: true, link: true, play: false });
  updatePlayButton();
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
  updatePlayButton();
  const preview = state.preview;
  const livestream = (camera && camera.livestream) || {};
  if (livestream.streaming) {
    if (!preview.active) startPreview();
    return;
  }
  if (preview.active) destroyPreview();
  if (state.streamStarting) {
    setPreviewBadge('Starting…', 'warn');
    showPreviewOverlay('Starting stream…', { play: false });
    return;
  }
  if (livestream.failed) {
    const message = livestream.description || 'Livestream failed';
    setPreviewBadge(livestream.state_name || 'Failed', 'error');
    showPreviewOverlay(message, { error: true, play: true, playLabel: 'Retry stream start' });
    return;
  }
  setPreviewBadge('Offline', 'muted');
  const errorMessage = state.lastStreamError || state.connectionError;
  if (errorMessage) {
    showPreviewOverlay(friendlyStreamError(errorMessage), { error: true, play: true, playLabel: 'Retry stream start' });
  } else {
    showPreviewOverlay('Stream is off', { play: true, playLabel: 'Start stream' });
  }
}

function isStreamingLive() {
  return Boolean(state.camera && state.camera.livestream && state.camera.livestream.streaming);
}

function updateSettingsLock(camera) {
  const streaming = Boolean(camera && camera.livestream && camera.livestream.streaming);
  const note = byId('settings-lock-note');
  if (note) note.hidden = !streaming;
  for (const rootId of ['settings-root', 'livestream-camera-settings']) {
    const root = byId(rootId);
    if (!root) continue;
    root.classList.remove('is-locked');
    root.querySelectorAll('select, input, button').forEach((control) => {
      control.disabled = control.dataset.saving === '1' || state.settingsSaving;
    });
  }
  updateSettingsSaveBar();
}

function updateSettingsSaveBar() {
  const bar = byId('settings-save-bar');
  if (!bar) return;
  const count = state.pendingSettings.size;
  bar.hidden = count === 0;
  setText('settings-pending-count', `${count} unsaved change${count === 1 ? '' : 's'}`);
  const save = byId('settings-save-button');
  const discard = byId('settings-discard-button');
  if (save) {
    save.disabled = state.settingsSaving || count === 0;
    save.textContent = state.settingsSaving
      ? 'Saving…'
      : (isStreamingLive() ? 'Save & restart stream' : 'Save changes');
  }
  if (discard) discard.disabled = state.settingsSaving || count === 0;
}

function renderCamera(camera) {
  const cam = camera || {};
  state.camera = camera || null;
  const battery = typeof cam.battery === 'number' ? cam.battery : -1;
  setText('battery-value', battery >= 0 ? `${battery}%` : '—');

  const modeParts = [];
  if (cam.flatmode_name) modeParts.push(cam.flatmode_name);
  else if (typeof cam.flatmode === 'number' && cam.flatmode >= 0) modeParts.push(`flatmode ${cam.flatmode}`);
  if (cam.preset_group_name && !modeParts.includes(cam.preset_group_name)) modeParts.push(cam.preset_group_name);
  setText('mode-value', modeParts.length ? modeParts.join(' / ') : '—');
  updatePreview(cam);
  updateSettingsLock(cam);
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

function settingOptions(setting) {
  const options = setting.options ? setting.options.slice() : [];
  if (!options.some((opt) => Number(opt.value) === Number(setting.value))) {
    options.push({ value: setting.value, label: String(setting.label != null ? setting.label : setting.value) });
  }
  return options;
}

function optionDisplayLabel(setting, opt) {
  const label = String(opt.label != null ? opt.label : opt.value);
  const isDefault = Object.prototype.hasOwnProperty.call(SETTING_DEFAULTS, setting.key)
    && Number(SETTING_DEFAULTS[setting.key]) === Number(opt.value);
  if (!isDefault || label.toLowerCase() === 'default') return label;
  return `${label} (default)`;
}

function isSliderSetting(setting) {
  return !isOnOff(setting) && Array.isArray(setting.options) && setting.options.length >= 3;
}

function buildSelect(setting, row, status) {
  const shell = document.createElement('div');
  shell.className = 'select-shell';
  const select = document.createElement('select');
  select.id = `setting-${setting.key}`;
  const options = settingOptions(setting);
  for (const opt of options) {
    const option = document.createElement('option');
    option.value = String(opt.value);
    option.textContent = optionDisplayLabel(setting, opt);
    select.appendChild(option);
  }
  select.value = String(setting.value);
  select.addEventListener('change', () => {
    stageSetting(setting, select, row, status, Number(select.value));
  });
  shell.append(select, makeIcon('i-chevron-down'));
  return { element: shell, control: select };
}

function syncSliderControl(control, setting, options) {
  const list = options || settingOptions(setting);
  control._settingOptions = list;
  const index = Math.max(0, list.findIndex((opt) => Number(opt.value) === Number(setting.value)));
  control.value = String(index);
  const output = control._settingOutput;
  if (output) output.textContent = optionDisplayLabel(setting, list[index] || { value: setting.value, label: setting.value });
}

function buildSlider(setting, row, status) {
  const wrapper = document.createElement('div');
  wrapper.className = 'slider-setting';
  const options = settingOptions(setting);
  const input = document.createElement('input');
  input.type = 'range';
  input.id = `setting-${setting.key}`;
  input.min = '0';
  input.max = String(Math.max(0, options.length - 1));
  input.step = '1';
  const output = document.createElement('output');
  output.className = 'slider-value';
  output.htmlFor = input.id;
  input._settingOutput = output;
  input._settingOptions = options;
  syncSliderControl(input, setting, options);
  input.addEventListener('input', () => {
    const opt = options[Number(input.value)] || options[0];
    if (opt) output.textContent = optionDisplayLabel(setting, opt);
  });
  input.addEventListener('change', () => {
    const opt = options[Number(input.value)] || options[0];
    if (opt) stageSetting(setting, input, row, status, Number(opt.value));
  });
  const endpoints = document.createElement('div');
  endpoints.className = 'slider-endpoints';
  const first = document.createElement('span');
  first.textContent = options.length ? optionDisplayLabel(setting, options[0]) : '';
  const last = document.createElement('span');
  last.textContent = options.length ? optionDisplayLabel(setting, options[options.length - 1]) : '';
  endpoints.append(first, last);
  wrapper.append(input, output, endpoints);
  return { element: wrapper, control: input };
}

function toggleDisplayLabel(setting, value) {
  const opt = (setting.options || []).find((item) => Number(item.value) === Number(value));
  const label = opt ? opt.label : (value ? 'on' : 'off');
  return optionDisplayLabel(setting, { value, label });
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
  text.dataset.toggleLabel = '1';
  text.textContent = toggleDisplayLabel(setting, setting.value);
  input.addEventListener('change', () => {
    const value = input.checked ? 1 : 0;
    text.textContent = toggleDisplayLabel(setting, value);
    stageSetting(setting, input, row, status, value);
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

  let built;
  if (isOnOff(setting)) built = buildToggle(setting, row, status);
  else if (isSliderSetting(setting)) built = buildSlider(setting, row, status);
  else built = buildSelect(setting, row, status);
  controls.append(built.element, status);
  row.append(label, controls);
  return row;
}

function buildCombinedIsoRow(minSetting, maxSetting) {
  const row = document.createElement('div');
  row.className = 'setting-row setting-row-combined';
  row.dataset.key = 'iso-range';
  row.dataset.search = `${searchText(minSetting)} ${searchText(maxSetting)}`;
  row.title = `iso-min (ID ${minSetting.id}), iso-max (ID ${maxSetting.id})`;

  const label = document.createElement('span');
  label.className = 'setting-name';
  label.textContent = 'ISO range';

  const controls = document.createElement('div');
  controls.className = 'setting-controls combined-controls';
  for (const [name, setting] of [['Min', minSetting], ['Max', maxSetting]]) {
    const group = document.createElement('div');
    group.className = 'combined-control';
    const groupLabel = document.createElement('label');
    groupLabel.className = 'combined-label';
    groupLabel.htmlFor = `setting-${setting.key}`;
    groupLabel.textContent = name;
    const status = document.createElement('span');
    status.className = 'setting-status';
    status.setAttribute('aria-live', 'polite');
    const built = buildSlider(setting, row, status);
    group.append(groupLabel, built.element, status);
    controls.append(group);
  }
  row.append(label, controls);
  return row;
}

function setCategoryDetailsOpen(details, open) {
  if (details.open === open) return;
  details.dataset.programmatic = '1';
  details.open = open;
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
      setCategoryDetailsOpen(category, true);
    } else {
      setCategoryDetailsOpen(category, state.categoryOpen.get(category.dataset.category) === true);
    }
  }
  const empty = byId('settings-empty');
  if (empty) empty.hidden = !(q && totalVisible === 0);
}

function renderLivestreamCameraSettings(settings, missing) {
  const container = byId('livestream-camera-settings');
  if (!container) return;
  container.replaceChildren();
  const byKey = new Map(settings.map((setting) => [setting.key, setting]));
  let count = 0;
  for (const key of LIVESTREAM_CAMERA_KEYS) {
    const setting = byKey.get(key);
    if (!setting) continue;
    container.appendChild(buildSettingRow(setting));
    count += 1;
  }
  if (!count) {
    const note = document.createElement('p');
    note.className = 'loading-note';
    const knownMissing = (missing || []).some((item) => LIVESTREAM_CAMERA_KEYS.includes(item.key));
    note.textContent = knownMissing
      ? 'Camera livestream settings are unavailable in the current mode.'
      : 'No camera livestream settings reported.';
    container.appendChild(note);
  }
}

function renderSettings(settings, missing) {
  const root = byId('settings-root');
  if (!root) return;
  root.replaceChildren();
  state.settings = new Map(settings.map((setting) => [setting.key, setting]));

  const drawerSettings = settings.filter((setting) => setting.category !== 'Livestream');
  const grouped = new Map();
  for (const setting of drawerSettings) {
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
    details.open = state.categoryOpen.get(category) === true;
    details.addEventListener('toggle', () => {
      if (details.dataset.programmatic === '1') {
        details.dataset.programmatic = '0';
        return;
      }
      if (state.filtering) return;
      state.categoryOpen.set(category, details.open);
    });

    const summary = document.createElement('summary');
    summary.className = 'category-summary';
    const icon = document.createElement('span');
    icon.className = 'category-icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.appendChild(makeIcon(CATEGORY_ICONS[category] || 'i-sliders'));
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
    summary.append(icon, title, glance, count, chevron);

    const grid = document.createElement('div');
    grid.className = 'settings-grid';
    const isoMin = items.find((item) => item.key === 'iso-min');
    const isoMax = items.find((item) => item.key === 'iso-max');
    const combineIso = Boolean(isoMin && isoMax && isSliderSetting(isoMin) && isSliderSetting(isoMax));
    if (combineIso) grid.appendChild(buildCombinedIsoRow(isoMin, isoMax));
    for (const setting of items) {
      if (combineIso && (setting.key === 'iso-min' || setting.key === 'iso-max')) continue;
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

  renderLivestreamCameraSettings(settings, missing);
  filterSettings(ui.searchInput ? ui.searchInput.value : '');
  updateSettingsLock(state.camera);
}

function refreshSettingControl(setting, control) {
  if (control.type === 'checkbox') {
    control.checked = Number(setting.value) === 1;
    const label = control.parentNode ? control.parentNode.querySelector('.toggle-label') : null;
    if (label) label.textContent = toggleDisplayLabel(setting, setting.value);
    return;
  }
  if (control.type === 'range') {
    syncSliderControl(control, setting);
    return;
  }
  const options = settingOptions(setting);
  control.replaceChildren();
  for (const opt of options) {
    const option = document.createElement('option');
    option.value = String(opt.value);
    option.textContent = optionDisplayLabel(setting, opt);
    control.appendChild(option);
  }
  control.value = String(setting.value);
}

function settingLabelForValue(setting, value) {
  const opt = (setting.options || []).find((item) => Number(item.value) === Number(value));
  return opt ? String(opt.label) : String(value);
}

function stageSetting(setting, control, row, status, newValue) {
  const existing = state.pendingSettings.get(setting.key);
  const original = existing ? existing.original : { value: setting.value, label: setting.label };
  if (Number(newValue) === Number(original.value)) {
    setting.value = original.value;
    setting.label = original.label;
    state.pendingSettings.delete(setting.key);
    refreshSettingControl(setting, control);
    row.classList.remove('pending', 'error', 'saved');
    row.dataset.search = searchText(setting);
    status.className = 'setting-status';
    status.textContent = '';
    status.title = '';
    updateCategoryGlances();
    updateSettingsSaveBar();
    return;
  }
  setting.value = newValue;
  setting.label = settingLabelForValue(setting, newValue);
  state.settings.set(setting.key, setting);
  state.pendingSettings.set(setting.key, {
    setting,
    control,
    row,
    status,
    value: newValue,
    original,
  });
  row.classList.remove('saved', 'error');
  row.classList.add('pending');
  row.dataset.search = searchText(setting);
  status.className = 'setting-status pending';
  status.textContent = 'Unsaved';
  status.title = '';
  updateCategoryGlances();
  updateSettingsSaveBar();
}

async function commitPendingSetting(item) {
  const { setting, control, row, status, value } = item;
  control.dataset.saving = '1';
  control.disabled = true;
  row.classList.remove('saved', 'error');
  status.className = 'setting-status saving';
  status.textContent = 'Saving';
  status.title = '';
  try {
    const data = await api(`/api/settings/${encodeURIComponent(setting.key)}`, {
      method: 'POST',
      body: { value: item.value },
    });
    const saved = data && data.setting ? data.setting : null;
    if (saved) {
      Object.assign(setting, saved);
    } else {
      setting.value = item.value;
      setting.label = String(item.value);
    }
    state.settings.set(setting.key, setting);
    const current = state.pendingSettings.get(setting.key);
    if (current && Number(current.value) === Number(value)) state.pendingSettings.delete(setting.key);
    refreshSettingControl(setting, control);
    row.dataset.search = searchText(setting);
    row.classList.remove('pending', 'error');
    row.classList.add('saved');
    updateCategoryGlances();
    status.className = 'setting-status saved';
    status.textContent = 'Saved';
    window.setTimeout(() => {
      if (status.textContent === 'Saved') {
        status.textContent = '';
        status.className = 'setting-status';
      }
    }, 1600);
    return true;
  } catch (err) {
    row.classList.add('error');
    status.className = 'setting-status error';
    status.textContent = 'Error';
    status.title = err.message;
    showToast(err.message, 'error');
    return false;
  } finally {
    delete control.dataset.saving;
  }
}

async function savePendingSettings() {
  if (state.settingsSaving || state.pendingSettings.size === 0) return;
  state.settingsSaving = true;
  const wasStreaming = isStreamingLive();
  const restartPayload = wasStreaming ? (state.progress.lastPayload || buildStreamPayload()) : null;
  let restartNeeded = false;
  updateSettingsLock(state.camera);
  try {
    if (wasStreaming) {
      try {
        await api('/api/stream/release', { method: 'POST', body: {} });
      } catch (err) {
        showToast(`Could not stop stream: ${err.message}`, 'error');
        return;
      }
      restartNeeded = true;
    }
    for (const item of Array.from(state.pendingSettings.values())) {
      await commitPendingSetting(item);
    }
  } finally {
    if (restartNeeded) {
      const payload = restartPayload || buildStreamPayload();
      if (payload) {
        try {
          await runStreamStart(payload);
        } catch (err) {
          showToast(`Could not restart stream: ${err.message}`, 'error');
        }
      }
    }
    state.settingsSaving = false;
    updateSettingsLock(state.camera);
    updateSettingsSaveBar();
  }
}

function discardPendingSettings() {
  if (state.settingsSaving) return;
  for (const item of state.pendingSettings.values()) {
    const { setting, control, row, status, original } = item;
    setting.value = original.value;
    setting.label = original.label;
    refreshSettingControl(setting, control);
    row.classList.remove('pending', 'error', 'saved');
    row.dataset.search = searchText(setting);
    status.className = 'setting-status';
    status.textContent = '';
    status.title = '';
  }
  state.pendingSettings.clear();
  updateCategoryGlances();
  updateSettingsSaveBar();
}

function refreshErrorOverlay() {
  const livestream = state.camera && state.camera.livestream;
  if (livestream && livestream.streaming) return;
  if (state.camera) renderCamera(state.camera);
  else updatePreview({});
}

const ADAPTER_NOTE_DEFAULT = 'Applies to the host bridge (Linux/BlueZ). Changing it reconnects the camera. macOS always uses the system default adapter.';

function adapterOptionLabel(adapter) {
  let label = adapter.name || '';
  if (adapter.alias) label += ` — ${adapter.alias}`;
  if (adapter.address) label += ` (${adapter.address})`;
  if (adapter.powered === false) label += ' (off)';
  return label;
}

function setAdapterNote(message, isError = false) {
  for (const id of ['adapter-note', 'pair-adapter-note']) {
    const note = byId(id);
    if (!note) continue;
    note.textContent = message;
    note.classList.toggle('error', Boolean(isError));
  }
}

function adapterSelectsLocked() {
  return Boolean(state.pairing.running || state.pairing.busy || state.adapters.busy);
}

function setAdapterSelectsDisabled(disabled) {
  for (const id of ['adapter-select', 'pair-adapter-select']) {
    const select = byId(id);
    if (select) select.disabled = Boolean(disabled);
  }
}

function fillAdapterSelect(select, selected, adapters) {
  if (!select) return;
  select.textContent = '';
  const auto = document.createElement('option');
  auto.value = '';
  auto.textContent = 'Automatic (system default)';
  select.appendChild(auto);
  let hasSelected = false;
  for (const adapter of adapters) {
    if (!adapter || !adapter.name) continue;
    const option = document.createElement('option');
    option.value = adapter.name;
    option.textContent = adapterOptionLabel(adapter);
    if (adapter.name === selected) hasSelected = true;
    select.appendChild(option);
  }
  if (selected && !hasSelected) {
    const option = document.createElement('option');
    option.value = selected;
    option.textContent = selected;
    select.appendChild(option);
  }
  select.value = selected;
  if (select.value !== selected) select.value = '';
  select.disabled = adapterSelectsLocked();
}

function renderAdapters(data) {
  const selected = data && typeof data.selected === 'string' && data.selected ? data.selected : '';
  const adapters = data && Array.isArray(data.adapters) ? data.adapters : [];
  state.adapters = { ...state.adapters, selected: selected || null, adapters };
  fillAdapterSelect(byId('adapter-select'), selected, adapters);
  fillAdapterSelect(byId('pair-adapter-select'), selected, adapters);
}

async function loadAdapters() {
  try {
    const data = await api('/api/adapters');
    renderAdapters(data);
    setAdapterNote(ADAPTER_NOTE_DEFAULT, false);
  } catch (err) {
    setAdapterNote(`Could not load Bluetooth adapters: ${err.message}`, true);
  }
}

async function handleAdapterChange(select) {
  const target = select || byId('adapter-select');
  if (!target) return;
  const value = target.value;
  state.adapters.busy = true;
  setAdapterSelectsDisabled(true);
  try {
    const data = await api('/api/adapter', { method: 'POST', body: { adapter: value || null } });
    renderAdapters(data);
    setAdapterNote(ADAPTER_NOTE_DEFAULT, false);
    const selected = state.adapters.selected;
    showToast(selected ? `Bluetooth adapter set to ${selected}` : 'Bluetooth adapter set to system default', 'success');
    if (state.pairing.visible) pollPairing();
    else pollStatus();
  } catch (err) {
    showToast(err.message, 'error');
    await loadAdapters();
  } finally {
    state.adapters.busy = false;
    setAdapterSelectsDisabled(adapterSelectsLocked());
  }
}

/* Pairing onboarding */
function setPairScreen(visible) {
  const show = Boolean(visible);
  state.pairing.visible = show;
  const pairScreen = byId('pair-screen');
  const monitorShell = byId('monitor-shell');
  const settingsToggle = byId('settings-toggle-button');
  const stageStatus = byId('stage-status');
  if (pairScreen) pairScreen.hidden = !show;
  if (monitorShell) monitorShell.hidden = show;
  if (stageStatus) stageStatus.hidden = show;
  if (settingsToggle) {
    settingsToggle.hidden = show;
    settingsToggle.disabled = show;
  }
  if (show) {
    if (state.settingsOpen) setSettingsDrawer(false, false);
  }
}

function pairLogLevel(level) {
  const value = String(level || 'info');
  return PAIR_LOG_LEVELS.includes(value) ? value : 'info';
}

function renderPairLog() {
  const list = byId('pair-log');
  if (!list) return;
  const pairing = state.pairing;
  const events = Array.isArray(pairing.events) ? pairing.events : [];
  const key = `${pairing.startedAt ?? ''}|${pairing.status}|${events
    .map((ev) => `${ev.seq ?? ''}:${ev.level ?? ''}:${ev.elapsed_ms ?? ''}:${ev.message ?? ''}`)
    .join('|')}`;
  if (key === pairing.renderedKey) return;
  pairing.renderedKey = key;
  list.replaceChildren();
  if (!events.length) {
    const hint = document.createElement('p');
    hint.className = 'pair-hint';
    if (pairing.running) hint.textContent = 'Waiting for pairing events…';
    else if (pairing.status === 'error') hint.textContent = 'No pairing events recorded.';
    else hint.textContent = 'Pairing progress will appear here.';
    list.appendChild(hint);
    return;
  }
  const items = document.createElement('ol');
  items.className = 'pair-log-list';
  for (const ev of events) {
    const level = pairLogLevel(ev && ev.level);
    const line = document.createElement('li');
    line.className = `pair-log-line pair-log-${level}`;
    const ms = Math.max(0, Number(ev && ev.elapsed_ms) || 0);
    const time = document.createElement('span');
    time.className = 'pair-log-time';
    time.textContent = formatElapsed(ms);
    time.title = `${ms} ms`;
    const message = document.createElement('span');
    message.className = 'pair-log-message';
    message.textContent = String((ev && ev.message) || '');
    line.append(time, message);
    items.appendChild(line);
  }
  list.appendChild(items);
  list.scrollTop = list.scrollHeight;
}

function renderPairingControls() {
  const pairing = state.pairing;
  const screen = byId('pair-screen');
  if (screen) screen.dataset.state = pairing.status;
  const statusEl = byId('pair-status');
  let statusText = 'Ready to pair. Put the camera in pairing mode, then choose Pair camera.';
  if (pairing.running || pairing.status === 'pairing') {
    statusText = `Pairing… ${formatElapsed(pairing.elapsedMs)} elapsed. Keep the camera awake and in pairing mode.`;
  } else if (pairing.status === 'error') {
    statusText = pairing.error ? `Pairing failed: ${pairing.error}` : 'Pairing failed.';
  } else if (pairing.status === 'connected' || pairing.connected) {
    statusText = 'GoPro connected.';
  }
  if (statusEl && statusEl.textContent !== statusText) statusEl.textContent = statusText;
  const button = byId('pair-button');
  if (button) {
    const busy = Boolean(pairing.running || pairing.busy);
    const label = busy ? 'Pairing…' : (pairing.status === 'error' ? 'Try again' : 'Pair camera');
    if (button.textContent !== label) button.textContent = label;
    button.setAttribute('aria-label', label);
    button.setAttribute('title', label);
    button.disabled = busy;
  }
  const cancel = byId('pair-cancel-button');
  if (cancel) {
    cancel.hidden = !pairing.running;
    cancel.disabled = Boolean(pairing.busy);
  }
  setAdapterSelectsDisabled(adapterSelectsLocked());
  renderPairLog();
}

function renderPairing(data) {
  const snapshot = data && typeof data === 'object' ? data : {};
  const pairing = state.pairing;
  const wasPairVisible = pairing.visible;
  const wasConnected = pairing.connected;
  const status = ['idle', 'pairing', 'connected', 'error'].includes(snapshot.status)
    ? snapshot.status
    : 'idle';
  const connected = Boolean(snapshot.connected);
  const everConnected = Boolean(snapshot.ever_connected);
  pairing.status = status;
  pairing.running = Boolean(snapshot.running);
  pairing.connected = connected;
  pairing.everConnected = everConnected;
  pairing.error = snapshot.error ? String(snapshot.error) : null;
  pairing.startedAt = snapshot.started_at ?? null;
  pairing.finishedAt = snapshot.finished_at ?? null;
  pairing.elapsedMs = Number.isFinite(Number(snapshot.elapsed_ms)) ? Number(snapshot.elapsed_ms) : 0;
  pairing.events = Array.isArray(snapshot.events) ? snapshot.events : [];
  const showPair = !connected && !everConnected;
  if (showPair !== pairing.visible) setPairScreen(showPair);
  if (!showPair && wasPairVisible) {
    loadState();
    pollStatus();
  }
  if (!showPair && connected && !wasConnected && !pairing.successToastShown) {
    pairing.successToastShown = true;
    showToast('GoPro connected', 'success');
  }
  renderPairingControls();
}

async function loadPairing() {
  if (state.pairing.pollInFlight) return null;
  state.pairing.pollInFlight = true;
  try {
    const data = await api('/api/pairing');
    if (data && typeof data === 'object') renderPairing(data);
    return data;
  } catch (err) {
    return null;
  } finally {
    state.pairing.pollInFlight = false;
  }
}

async function pollPairing() {
  if (document.hidden) return;
  if (!state.pairing.visible && !state.pairing.running) return;
  await loadPairing();
}

async function handleStartPairing() {
  if (state.pairing.busy) return;
  state.pairing.busy = true;
  renderPairingControls();
  try {
    const data = await api('/api/pairing/start', { method: 'POST', body: {} });
    if (data && typeof data === 'object') renderPairing(data);
  } catch (err) {
    showToast(err.message, 'error');
    await loadPairing();
  } finally {
    state.pairing.busy = false;
    renderPairingControls();
  }
}

async function handleCancelPairing() {
  if (state.pairing.busy) return;
  state.pairing.busy = true;
  renderPairingControls();
  try {
    const data = await api('/api/pairing/cancel', { method: 'POST', body: {} });
    if (data && typeof data === 'object') renderPairing(data);
  } catch (err) {
    showToast(err.message, 'error');
    await loadPairing();
  } finally {
    state.pairing.busy = false;
    renderPairingControls();
  }
}

function shouldIgnoreUnpairedError(err) {
  return Boolean(
    err && err.status === 503 && (state.pairing.visible || !state.pairing.everConnected),
  );
}

async function loadState() {
  setConnection('loading');
  try {
    const data = await api('/api/state');
    state.pollErrorShown = false;
    state.connectionError = null;
    setConnection('online');
    renderCamera(data.camera);
    renderSettings(data.settings || [], data.missing || []);
  } catch (err) {
    if (shouldIgnoreUnpairedError(err)) return;
    state.connectionError = err.message;
    setConnection('offline');
    showToast(err.message, 'error');
    refreshErrorOverlay();
  }
}

async function pollStatus() {
  if (state.pairing.visible) return;
  if (document.hidden || state.statusPollInFlight) return;
  state.statusPollInFlight = true;
  try {
    const data = await api('/api/status');
    state.pollErrorShown = false;
    state.connectionError = null;
    setConnection('online');
    renderCamera(data.camera);
  } catch (err) {
    if (shouldIgnoreUnpairedError(err)) return;
    state.connectionError = err.message;
    setConnection('offline');
    if (!state.pollErrorShown) {
      state.pollErrorShown = true;
      showToast(err.message, 'error');
    }
    refreshErrorOverlay();
  } finally {
    state.statusPollInFlight = false;
  }
}

/* Stream controls */
function setStreamBusy(busy) {
  state.streamBusy = busy;
  for (const id of ['start-button', 'stop-button', 'release-button', 'sleep-button']) {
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

/* Stream start progress */
function formatElapsed(ms) {
  const totalSeconds = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

function formatEventDelta(ms) {
  const value = Math.max(0, Number(ms) || 0);
  if (value < 1000) return `+${Math.round(value)}ms`;
  const seconds = value / 1000;
  return `+${seconds >= 10 ? seconds.toFixed(0) : seconds.toFixed(1)}s`;
}

function progressElapsedMs() {
  const data = state.progress.data;
  const local = state.progress.localStartedAt ? Math.max(0, Date.now() - state.progress.localStartedAt) : 0;
  if (data && Number.isFinite(data.elapsed_ms)) {
    return state.progress.running ? Math.max(data.elapsed_ms, local) : data.elapsed_ms;
  }
  return local;
}

function updateProgressChip(elapsedText) {
  const chip = byId('progress-open-button');
  const text = byId('progress-chip-text');
  if (!chip) return;
  const show = state.progress.running && !state.progress.visible;
  chip.hidden = !show;
  if (text && elapsedText) text.textContent = `Starting ${elapsedText}`;
}

function showProgressPanel() {
  state.progress.visible = true;
  const panel = byId('stream-progress');
  if (panel) panel.hidden = false;
  renderProgressPanel();
}

function hideProgressPanel() {
  state.progress.visible = false;
  const panel = byId('stream-progress');
  if (panel) panel.hidden = true;
  updateProgressChip(formatElapsed(progressElapsedMs()));
}

function renderProgressPanel() {
  const panel = byId('stream-progress');
  if (!panel) return;
  const running = Boolean(state.progress.running);
  const data = state.progress.data;
  const events = data && Array.isArray(data.events) ? data.events : [];
  const errorMessage = state.progress.lastError;
  const failed = Boolean(errorMessage);
  const succeeded = !running && !failed && Boolean(data && data.ok === true);
  panel.classList.toggle('is-running', running && !failed);
  panel.classList.toggle('is-ok', succeeded);
  panel.classList.toggle('is-error', failed);

  const titleEl = byId('progress-title');
  const stepEl = byId('progress-step');
  const elapsedEl = byId('progress-elapsed');
  const bar = byId('progress-bar');
  const resultEl = byId('progress-result');
  const retryButton = byId('progress-retry-button');
  const closeButton = byId('progress-close-button');
  const hideButton = byId('progress-hide-button');

  let stepText;
  if (failed) stepText = friendlyStreamError(errorMessage);
  else if (succeeded) stepText = 'Live preview is ready';
  else if (data && (data.current_message || data.current_step)) {
    stepText = data.current_message || String(data.current_step);
  } else stepText = 'Starting stream…';

  const titleText = failed ? 'Stream failed' : (succeeded ? 'Stream started' : 'Starting stream');
  if (titleEl && titleEl.textContent !== titleText) titleEl.textContent = titleText;
  if (stepEl && stepEl.textContent !== stepText) stepEl.textContent = stepText;

  const elapsedMs = progressElapsedMs();
  const elapsedText = formatElapsed(elapsedMs);
  if (elapsedEl && elapsedEl.textContent !== elapsedText) elapsedEl.textContent = elapsedText;

  let fraction = 0.05;
  if (failed || succeeded) {
    fraction = 1;
  } else if (running) {
    const steps = events.map((ev) => ev && ev.step).filter(Boolean);
    if (data && data.current_step) steps.push(data.current_step);
    for (const step of steps) {
      if (PROGRESS_STEPS[step] !== undefined) fraction = Math.max(fraction, PROGRESS_STEPS[step]);
    }
    if (data && Number.isFinite(data.elapsed_ms)) {
      fraction = Math.max(fraction, Math.min(0.92, 0.05 + (data.elapsed_ms / 45000) * 0.6));
    }
  }
  if (bar) bar.style.width = `${Math.round(Math.max(0, Math.min(1, fraction)) * 100)}%`;

  const list = byId('progress-log');
  if (list) {
    const key = events
      .map((ev) => `${ev.seq ?? ''}:${ev.level ?? ''}:${ev.step ?? ''}:${ev.message ?? ''}:${ev.elapsed_ms ?? ''}`)
      .join('|');
    if (key !== state.progress.renderedKey) {
      state.progress.renderedKey = key;
      list.replaceChildren();
      if (!events.length) {
        const li = document.createElement('li');
        li.className = 'progress-event level-info';
        const message = document.createElement('span');
        message.className = 'event-message';
        message.style.gridColumn = '1 / -1';
        message.textContent = running ? 'Waiting for progress updates…' : 'No progress events recorded.';
        li.appendChild(message);
        list.appendChild(li);
      } else {
        for (const ev of events) {
          const li = document.createElement('li');
          li.className = `progress-event level-${ev.level || 'info'}`;
          const time = document.createElement('span');
          time.className = 'event-time';
          const ms = Number(ev.elapsed_ms) || 0;
          time.textContent = formatEventDelta(ms);
          time.title = `${ms} ms`;
          const dot = document.createElement('span');
          dot.className = 'event-dot';
          dot.setAttribute('aria-hidden', 'true');
          const step = document.createElement('span');
          step.className = 'event-step';
          step.textContent = String(ev.step || '').replace(/_/g, ' ');
          const message = document.createElement('span');
          message.className = 'event-message';
          message.textContent = ev.message || '';
          li.append(time, dot, step, message);
          list.appendChild(li);
        }
        list.scrollTop = list.scrollHeight;
        const wrap = list.parentElement;
        if (wrap) wrap.scrollTop = wrap.scrollHeight;
      }
    }
  }

  let resultText = '';
  if (failed) resultText = 'Check the camera and bridge connection, then retry.';
  else if (succeeded) {
    const url = (data && data.url) || state.resolvedUrl || '';
    resultText = url ? `Streaming to ${url}` : 'Stream started';
  }
  if (resultEl && resultEl.textContent !== resultText) resultEl.textContent = resultText;
  if (retryButton) retryButton.hidden = !failed;
  if (closeButton) closeButton.hidden = running && !failed ? true : false;
  if (hideButton) hideButton.hidden = !(running && !failed);
  updateProgressChip(elapsedText);
}

function startProgressPolling() {
  stopProgressPolling();
  pollProgress();
  state.progress.pollTimer = window.setInterval(pollProgress, 300);
}

function stopProgressPolling() {
  if (state.progress.pollTimer !== null) {
    window.clearInterval(state.progress.pollTimer);
    state.progress.pollTimer = null;
  }
}

function startProgressTicker() {
  stopProgressTicker();
  state.progress.tickTimer = window.setInterval(() => {
    if (state.progress.visible) renderProgressPanel();
    else updateProgressChip(formatElapsed(progressElapsedMs()));
  }, 200);
}

function stopProgressTicker() {
  if (state.progress.tickTimer !== null) {
    window.clearInterval(state.progress.tickTimer);
    state.progress.tickTimer = null;
  }
}

async function pollProgress() {
  if (state.progress.pollInFlight) return;
  state.progress.pollInFlight = true;
  try {
    const data = await api('/api/stream/progress');
    if (data && typeof data === 'object') {
      state.progress.data = data;
      state.progress.pollFailed = false;
    }
  } catch (err) {
    state.progress.pollFailed = true;
  } finally {
    state.progress.pollInFlight = false;
  }
  if (state.progress.visible) renderProgressPanel();
  else updateProgressChip(formatElapsed(progressElapsedMs()));
}

function beginStreamProgress(payload) {
  stopProgressPolling();
  stopProgressTicker();
  state.progress.data = null;
  state.progress.running = true;
  state.progress.localStartedAt = Date.now();
  state.progress.lastError = null;
  state.progress.lastPayload = payload;
  state.progress.pollFailed = false;
  state.progress.renderedKey = null;
  state.progress.visible = true;
  const panel = byId('stream-progress');
  if (panel) panel.hidden = false;
  renderProgressPanel();
  startProgressPolling();
  startProgressTicker();
}

async function waitForProgressSettled() {
  const deadline = Date.now() + 1500;
  while (Date.now() < deadline) {
    const data = state.progress.data;
    if (data && data.running === false) return;
    if (state.progress.pollFailed && !data) return;
    await new Promise((resolve) => window.setTimeout(resolve, 120));
  }
}

function finishStreamProgress(ok, options = {}) {
  state.progress.running = false;
  stopProgressPolling();
  stopProgressTicker();
  const now = Date.now();
  const previous = state.progress.data;
  const elapsed = previous && Number.isFinite(previous.elapsed_ms)
    ? previous.elapsed_ms
    : Math.max(0, now - state.progress.localStartedAt);
  const existingEvents = previous && Array.isArray(previous.events) ? previous.events : [];
  const url = options.url || (previous && previous.url) || state.resolvedUrl || null;
  state.progress.data = {
    ...(previous || {}),
    running: false,
    ok: Boolean(ok),
    url,
    started_at: (previous && previous.started_at) || state.progress.localStartedAt / 1000,
    finished_at: (previous && previous.finished_at) || now / 1000,
    elapsed_ms: elapsed,
    current_step: ok ? 'done' : 'error',
    current_message: ok ? 'Streaming' : (options.error || 'Stream failed'),
    events: existingEvents,
  };
  state.progress.lastError = ok ? null : friendlyStreamError(options.error || 'Stream failed');
  state.progress.visible = true;
  const panel = byId('stream-progress');
  if (panel) panel.hidden = false;
  renderProgressPanel();
  updateProgressChip(formatElapsed(elapsed));
}

/* Stream start flow */
function buildStreamPayload() {
  const form = byId('start-form');
  if (!form) return null;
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

  const rawBitrate = form.elements.bitrate.value.trim();
  const bitrate = Number(rawBitrate);
  if (!rawBitrate || !Number.isInteger(bitrate) || bitrate < 0) {
    showToast('stream bitrate must be a non-negative integer', 'error');
    return null;
  }
  payload.min_bitrate = bitrate;
  payload.max_bitrate = bitrate;
  payload.start_bitrate = bitrate;
  return payload;
}

async function startStreamFromUi() {
  if (state.streamBusy) return;
  const payload = buildStreamPayload();
  if (!payload) return;
  await runStreamStart(payload);
}

async function runStreamStart(payload) {
  if (state.streamBusy) return;
  state.streamBusy = true;
  state.streamStarting = true;
  state.lastStreamError = null;
  setStreamBusy(true);
  if (state.camera) updatePreview(state.camera);
  beginStreamProgress(payload);
  let result = null;
  let failure = null;
  try {
    result = await api('/api/stream/start', { method: 'POST', body: payload });
  } catch (err) {
    failure = err;
  }
  try {
    if (failure) {
      await waitForProgressSettled();
      const message = friendlyStreamError(failure.message);
      state.lastStreamError = message;
      finishStreamProgress(false, { error: message });
      showToast(message, 'error');
    } else {
      await waitForProgressSettled();
      const url = result && result.url ? result.url : state.resolvedUrl;
      if (result && result.camera) renderCamera(result.camera);
      if (url) showResolvedUrl(url);
      state.lastStreamError = null;
      finishStreamProgress(true, { url });
      pollMonitor();
      showToast(url ? `Streaming to ${url}` : 'Stream started', 'success');
    }
  } finally {
    state.streamStarting = false;
    state.streamBusy = false;
    setStreamBusy(false);
    updatePreview(state.camera || {});
  }
}

async function handleStartStream(event) {
  event.preventDefault();
  await startStreamFromUi();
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

function init() {
  setPairScreen(true);
  initTheme();
  ui.copyUrlButton = byId('copy-url-button');
  ui.searchInput = byId('settings-search');
  setSoundLimit(loadSoundLimit(), false);
  setDenoiseAmount(loadDenoiseAmount(), false);
  setRumbleHz(loadRumbleHz(), false);
  setRumbleAmount(loadRumbleAmount(), false);
  loadSoundBandState();
  updateBandUI(true);
  state.calibrationResult = loadCalibrationResult();
  updateCalibrationResult(state.calibrationResult);
  updateDenoiseUI();
  resetAudioUI();
  updateAudioToggleButton();
  readSpectrumPalette();
  setAudioExpanded(false);
  setStatsExpanded(false);
  applyVideoRotation(loadVideoRotation(), false);
  const videoRotation = byId('video-rotation');
  if (videoRotation) videoRotation.addEventListener('change', handleVideoRotationChange);
  applyVideoZoom(loadVideoZoom(), false);
  const videoZoom = byId('video-zoom');
  if (videoZoom) videoZoom.addEventListener('change', handleVideoZoomChange);
  const streamBitrate = byId('stream-bitrate');
  if (streamBitrate) {
    const updateBitrateLabel = () => {
      const output = byId('stream-bitrate-value');
      if (output) output.textContent = `${streamBitrate.value} kbps`;
    };
    streamBitrate.addEventListener('input', updateBitrateLabel);
    updateBitrateLabel();
  }
  const soundSlider = byId('sound-limit');
  if (soundSlider) {
    soundSlider.addEventListener('input', () => setSoundLimit(soundSlider.value, true));
  }
  const denoiseSlider = byId('denoise-amount');
  if (denoiseSlider) {
    denoiseSlider.addEventListener('input', () => setDenoiseAmount(Number(denoiseSlider.value) / 100, true, false));
    denoiseSlider.addEventListener('change', () => setDenoiseAmount(Number(denoiseSlider.value) / 100, true, true));
  }
  const rumbleSlider = byId('rumble-cutoff');
  if (rumbleSlider) {
    rumbleSlider.addEventListener('input', () => setRumbleHz(Number(rumbleSlider.value), true, false));
    rumbleSlider.addEventListener('change', () => setRumbleHz(Number(rumbleSlider.value), true, true));
  }
  const rumbleAmountSlider = byId('rumble-amount');
  if (rumbleAmountSlider) {
    rumbleAmountSlider.addEventListener('input', () => setRumbleAmount(Number(rumbleAmountSlider.value), true, false));
    rumbleAmountSlider.addEventListener('change', () => setRumbleAmount(Number(rumbleAmountSlider.value), true, true));
  }
  const calibrateButton = byId('audio-calibrate-button');
  if (calibrateButton) calibrateButton.addEventListener('click', handleCalibrationClick);
  const bandSelect = byId('sound-band');
  if (bandSelect) {
    bandSelect.addEventListener('change', () => setSoundBand(bandSelect.value, true));
  }
  const bandLowInput = byId('sound-band-low');
  if (bandLowInput) {
    bandLowInput.addEventListener('change', () => {
      const value = Number(bandLowInput.value);
      const valid = Number.isFinite(value) && bandLowInput.value.trim() !== '';
      setSoundBandRange(valid ? value : state.soundBandLow, state.soundBandHigh, true, 'low');
    });
  }
  const bandHighInput = byId('sound-band-high');
  if (bandHighInput) {
    bandHighInput.addEventListener('change', () => {
      const value = Number(bandHighInput.value);
      const valid = Number.isFinite(value) && bandHighInput.value.trim() !== '';
      setSoundBandRange(state.soundBandLow, valid ? value : state.soundBandHigh, true, 'high');
    });
  }
  const adapterSelect = byId('adapter-select');
  if (adapterSelect) {
    adapterSelect.addEventListener('change', () => { handleAdapterChange(adapterSelect); });
  }
  const pairAdapterSelect = byId('pair-adapter-select');
  if (pairAdapterSelect) {
    pairAdapterSelect.addEventListener('change', () => { handleAdapterChange(pairAdapterSelect); });
  }
  const pairButton = byId('pair-button');
  if (pairButton) pairButton.addEventListener('click', handleStartPairing);
  const pairCancelButton = byId('pair-cancel-button');
  if (pairCancelButton) pairCancelButton.addEventListener('click', handleCancelPairing);
  const audioToggle = byId('audio-toggle-button');
  if (audioToggle) audioToggle.addEventListener('click', handleAudioToggle);
  const startButton = byId('start-button');
  if (startButton) startButton.addEventListener('click', handlePlayPreview);
  initPlayerTools();
  const audioPanelToggle = byId('audio-panel-toggle');
  if (audioPanelToggle) audioPanelToggle.addEventListener('click', () => setAudioExpanded(!state.audioExpanded));
  const audioPanelButton = byId('audio-panel-button');
  if (audioPanelButton) audioPanelButton.addEventListener('click', () => setAudioExpanded(!state.audioExpanded));
  const statsToggle = byId('stats-toggle-button');
  if (statsToggle) statsToggle.addEventListener('click', () => setStatsExpanded(!state.statsExpanded));
  const statsPanelButton = byId('stats-panel-button');
  if (statsPanelButton) statsPanelButton.addEventListener('click', () => setStatsExpanded(!state.statsExpanded));
  const settingsToggle = byId('settings-toggle-button');
  if (settingsToggle) settingsToggle.addEventListener('click', () => setSettingsDrawer(!state.settingsOpen));
  const settingsClose = byId('settings-close-button');
  if (settingsClose) settingsClose.addEventListener('click', () => setSettingsDrawer(false));
  const settingsSave = byId('settings-save-button');
  if (settingsSave) settingsSave.addEventListener('click', savePendingSettings);
  const settingsDiscard = byId('settings-discard-button');
  if (settingsDiscard) settingsDiscard.addEventListener('click', discardPendingSettings);
  const settingsBackdrop = byId('settings-backdrop');
  if (settingsBackdrop) settingsBackdrop.addEventListener('click', () => setSettingsDrawer(false));
  const progressHide = byId('progress-hide-button');
  if (progressHide) progressHide.addEventListener('click', hideProgressPanel);
  const progressClose = byId('progress-close-button');
  if (progressClose) progressClose.addEventListener('click', hideProgressPanel);
  const progressOpen = byId('progress-open-button');
  if (progressOpen) progressOpen.addEventListener('click', showProgressPanel);
  const progressRetry = byId('progress-retry-button');
  if (progressRetry) {
    progressRetry.addEventListener('click', () => {
      const payload = state.progress.lastPayload || buildStreamPayload();
      if (payload) runStreamStart(payload);
    });
  }

  const video = byId('stream-video');
  if (video) {
    video.muted = false;
    video.addEventListener('playing', () => {
      if (!state.preview.active) return;
      state.preview.recover = 0;
      state.preview.playing = true;
      hidePreviewOverlay();
      setPreviewBadge('Live', 'live');
      updatePlayButton();
      resumeAudio();
      startAudioMeter();
      startSpectrum();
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
  if (ui.copyUrlButton) ui.copyUrlButton.addEventListener('click', handleCopyUrl);
  if (ui.searchInput) {
    ui.searchInput.addEventListener('input', () => filterSettings(ui.searchInput.value));
  }
  document.addEventListener('keydown', (event) => {
    if (state.preview.active) resumeAudio();
    if (event.key === 'Tab') {
      trapDrawerFocus(event);
      return;
    }
    if (event.key !== 'Escape') return;
    if (state.settingsOpen) {
      event.preventDefault();
      setSettingsDrawer(false);
      return;
    }
  });
  document.addEventListener('pointerdown', () => {
    if (state.preview.active) resumeAudio();
  }, { capture: true });

  loadPairing();
  loadAdapters();
  loadAudioProcessing();
  pollMonitor();
  updateTelemetry();
  window.setInterval(() => {
    if (state.pairing.visible) {
      pollPairing();
      return;
    }
    pollStatus();
    pollMonitor();
  }, 2000);
  window.setInterval(() => {
    if (!document.hidden && (state.pairing.visible || state.pairing.running)) pollPairing();
  }, 1000);
  window.setInterval(() => {
    if (!document.hidden) updateTelemetry();
  }, 500);
  window.addEventListener('resize', () => {
    drawSpectrumFrame(state.preview.active);
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      stopSpectrum();
    } else {
      if (state.preview.active && state.audioExpanded) startSpectrum();
      if (state.pairing.visible || state.pairing.running) pollPairing();
      else pollStatus();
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
