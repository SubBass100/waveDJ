'use strict';
/* waveDJ web UI - plain JS, no build step. */

// ------------------------------------------------------------------ helpers
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'html') el.innerHTML = v; // only used with trusted ICONS
    else if (k in el && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const svg = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
const ICONS = {
  play: svg('M8 5v14l11-7z'),
  pause: svg('M6 5h4v14H6zM14 5h4v14h-4z'),
  stop: svg('M6 6h12v12H6z'),
  prev: svg('M6 6h2v12H6zM9.5 12l8.5 6V6z'),
  next: svg('M16 6h2v12h-2zM6 18l8.5-6L6 6z'),
  vol: svg('M3 9v6h4l5 5V4L7 9H3zm13.5 3A4.5 4.5 0 0 0 14 8v8a4.5 4.5 0 0 0 2.5-4z'),
  plus: svg('M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6z'),
  trash: svg('M6 19a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7H6zM19 4h-3.5l-1-1h-5l-1 1H5v2h14z'),
  close: svg('M19 6.4 17.6 5 12 10.6 6.4 5 5 6.4 10.6 12 5 17.6 6.4 19 12 13.4 17.6 19 19 17.6 13.4 12z'),
};

function fmt(sec) {
  if (sec === null || sec === undefined || isNaN(sec)) return '–:––';
  sec = Math.max(0, Math.floor(sec));
  const hrs = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (hrs ? hrs + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0');
}
const trackLabel = (t) => t ? (t.artist ? `${t.artist} – ${t.title}` : t.title) : '';
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const KIND_LABEL = { music: 'Music', announcement: 'Announcements' };

function toast(msg, isErr = false) {
  const el = h('div', { class: 'toast' + (isErr ? ' err' : '') }, msg);
  $('#toasts').append(el);
  setTimeout(() => el.remove(), isErr ? 6000 : 3000);
}

class ApiError extends Error {}
async function api(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(url, opts);
  if (r.status === 401 && !url.startsWith('/api/auth')) {
    showLogin(false);
    throw new ApiError('Please log in');
  }
  const data = r.headers.get('content-type')?.includes('json') ? await r.json() : null;
  if (!r.ok) {
    let msg = data?.detail ?? r.statusText;
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join('; ');
    throw new ApiError(msg);
  }
  return data;
}
// Run an action and show errors as toasts.
async function act(fn, okMsg) {
  try {
    const r = await fn();
    if (okMsg) toast(okMsg);
    return r;
  } catch (e) {
    toast(e.message || String(e), true);
    return undefined;
  }
}

// -------------------------------------------------------------------- state
const S = {
  state: null,
  posAt: performance.now(),
  playlists: [],
  sets: [],
  plTracks: {}, // pid -> tracks (cache for the player queues)
  plVersion: 0,
  tab: 'player',
  lib: { kind: 'music', folder: '', tracks: [], folders: [], selected: new Set() },
  editorPid: null,
  listening: false,
  resumeListen: false,
  ws: null,
};

// --------------------------------------------------------------------- auth
let setupMode = false;
function showLogin(setup) {
  setupMode = setup;
  $('#login').classList.remove('hidden');
  $('#login-hint').textContent = setup
    ? 'Welcome! Choose an admin password for this waveDJ.'
    : 'Enter the admin password.';
  $('#login-password2').classList.toggle('hidden', !setup);
  $('#login-password2').required = setup;
  $('#login-submit').textContent = setup ? 'Create password' : 'Log in';
  $('#login-password').focus();
}

$('#login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const pw = $('#login-password').value;
  $('#login-error').textContent = '';
  if (setupMode && pw !== $('#login-password2').value) {
    $('#login-error').textContent = 'Passwords do not match';
    return;
  }
  try {
    await api('POST', setupMode ? '/api/auth/setup' : '/api/auth/login', { password: pw });
    $('#login').classList.add('hidden');
    $('#login-password').value = $('#login-password2').value = '';
    start();
  } catch (err) {
    $('#login-error').textContent = err.message;
  }
});

$('#logout-btn').addEventListener('click', async () => {
  await api('POST', '/api/auth/logout');
  if (S.ws) S.ws.close();
  stopListening();
  showLogin(false);
});

const THEMES = { blue: '#3b82f6', red: '#ef4444', cyan: '#22d3ee', green: '#22c55e', yellow: '#facc15', purple: '#a855f7' };
function applyTheme(t) {
  if (!THEMES[t]) t = 'blue';
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem('wavedj-theme', t); } catch { /* private mode */ }
  const c = encodeURIComponent(THEMES[t]);
  const icon = document.querySelector('link[rel=icon]');
  if (icon) icon.href = `data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='10' fill='${c}'/%3E%3Ccircle cx='12' cy='12' r='3' fill='%23111'/%3E%3C/svg%3E`;
  $$('#theme-swatches .swatch').forEach((b) => b.classList.toggle('on', b.dataset.theme === t));
}
$('#theme-swatches').replaceChildren(...Object.entries(THEMES).map(([name, color]) => h('button', {
  type: 'button', class: 'swatch', 'data-theme': name,
  onclick: async () => {
    applyTheme(name);
    await act(() => api('PUT', '/api/settings', { theme: name }), `Theme: ${name}`);
  },
}, h('i', { style: `background:${color}` }), name[0].toUpperCase() + name.slice(1))));

async function boot() {
  const a = await (await fetch('/api/auth')).json();
  applyTheme(a.theme);
  if (!a.authenticated) showLogin(a.setup_required);
  else start();
}

let started = false;
async function start() {
  connectWS();
  await Promise.all([loadPlaylists(), loadSets()]);
  if (!started) {
    started = true;
    setInterval(tickProgress, 250);
  }
  showTab(location.hash.slice(1) || 'player');
  refreshNetwork();
}

// ---------------------------------------------------------------- websocket
let wsBackoff = 1000;
function connectWS() {
  if (S.ws && S.ws.readyState <= 1) return;
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  S.ws = ws;
  ws.onopen = () => {
    wsBackoff = 1000;
    $('#conn').classList.add('hidden');
  };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onclose = (ev) => {
    if (S.ws !== ws) return;
    if (ev.code === 4401) { showLogin(false); return; }
    $('#conn').classList.remove('hidden');
    setTimeout(connectWS, wsBackoff);
    wsBackoff = Math.min(wsBackoff * 2, 10000);
  };
}

function onMessage(msg) {
  switch (msg.type) {
    case 'state':
      S.state = msg.state;
      S.posAt = performance.now();
      renderPlayer();
      break;
    case 'pos':
      if (S.state) {
        S.state.position = msg.position;
        if (msg.duration) S.state.duration = msg.duration;
        S.posAt = performance.now();
      }
      break;
    case 'volume':
      if (S.state) { S.state.volume = msg.volume; renderVolume(); }
      break;
    case 'library':
      invalidateTracks();
      loadPlaylists();
      if (S.tab === 'library' && msg.kinds.includes(S.lib.kind)) loadLibrary();
      if (S.tab === 'playlists') renderEditor();
      break;
    case 'playlists':
      invalidateTracks();
      loadPlaylists();
      if (S.tab === 'playlists') renderEditor();
      break;
    case 'sets':
      loadSets();
      break;
    case 'network':
      if (msg.error) toast(`Network change failed: ${msg.error}`, true);
      refreshNetwork();
      break;
    case 'theme':
      applyTheme(msg.theme);
      break;
    case 'audio':
      if (S.tab === 'settings') loadAudio();
      break;
    case 'storage':
      onStorageMessage(msg.job);
      break;
    case 'schedule':
      if (S.state) { S.state.next_event = msg.next_event; renderNextEvent(); }
      if (S.tab === 'schedule') loadSchedule();
      break;
  }
}

// --------------------------------------------------------------------- tabs
function showTab(tab) {
  if (!$('#tab-' + tab)) tab = 'player';
  S.tab = tab;
  $$('#tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  $$('.tab').forEach((s) => s.classList.toggle('hidden', s.id !== 'tab-' + tab));
  history.replaceState(null, '', '#' + tab);
  if (tab === 'library') loadLibrary();
  if (tab === 'playlists') { renderPlaylistLists(); renderEditor(); renderSets(); }
  if (tab === 'schedule') loadSchedule();
  if (tab === 'settings') loadSettings();
}
$$('#tabs button').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.tab)));

// ------------------------------------------------------------ data loading
async function loadPlaylists() {
  S.playlists = await api('GET', '/api/playlists');
  renderPlaylistSelects();
  if (S.tab === 'playlists') renderPlaylistLists();
  if (S.tab === 'library') renderAddTarget();
  if (S.state) renderPlayer();
}
async function loadSets() {
  S.sets = await api('GET', '/api/sets');
  renderSetSelect();
  if (S.tab === 'playlists') renderSets();
}
function invalidateTracks() { S.plTracks = {}; S.plVersion++; }
const playlistsOf = (kind) => S.playlists.filter((p) => p.kind === kind);

async function playlistTracks(pid) {
  if (!pid) return [];
  if (!S.plTracks[pid]) {
    S.plTracks[pid] = api('GET', `/api/playlists/${pid}`).then((p) => p.tracks).catch(() => []);
  }
  return S.plTracks[pid];
}

// ------------------------------------------------------------------ player
function renderPlaylistSelects() {
  for (const [sel, kind] of [['#music-playlist', 'music'], ['#ann-playlist', 'announcement']]) {
    const el = $(sel);
    const cur = el.value;
    el.replaceChildren(
      h('option', { value: '' }, kind === 'music' ? '— choose music playlist —' : '— no announcements —'),
      ...playlistsOf(kind).map((p) => h('option', { value: p.id }, `${p.name} (${p.count})`)),
    );
    el.value = cur;
  }
}

function renderSetSelect() {
  const el = $('#set-select');
  el.replaceChildren(h('option', { value: '' }, '— custom —'), ...S.sets.map((s) => h('option', { value: s.id }, s.name)));
  el.value = S.state?.active_set_id ?? '';
}

function renderVolume() {
  const v = Math.round(S.state.volume);
  if (document.activeElement !== $('#volume')) $('#volume').value = v;
  $('#volume-val').textContent = v;
}

function renderNextEvent() {
  const ne = S.state?.next_event;
  const chip = $('#next-event');
  if (ne?.today) S.boxToday = ne.today;
  if (!ne) { chip.classList.add('hidden'); return; }
  chip.classList.remove('hidden');
  chip.textContent = `Next: ${ne.label} · ${dayLabel(ne.time.slice(0, 10))} ${ne.time.slice(11, 16)}`;
}

function dayLabel(isoDate) {
  const today = S.boxToday || new Date().toISOString().slice(0, 10);
  if (isoDate === today) return 'today';
  return new Date(isoDate + 'T12:00:00Z').toLocaleDateString(undefined, { weekday: 'short', timeZone: 'UTC' });
}

let queueKeys = { music: '', announcement: '' };
function renderPlayer() {
  const st = S.state;
  if (!st) return;
  document.body.classList.toggle('playing', st.state === 'playing');
  $('#btn-play').innerHTML = st.state === 'playing' ? ICONS.pause : ICONS.play;

  const err = $('#error-banner');
  const errMsg = st.storage_busy ? 'Storage is being switched — see Settings → Storage.'
    : st.storage_offline ? 'Storage offline — the USB drive or network share is not available (Settings → Storage).'
    : st.error || st.schedule_error;
  err.classList.toggle('hidden', !errMsg);
  err.textContent = errMsg || '';

  if (document.activeElement !== $('#set-select')) $('#set-select').value = st.active_set_id ?? '';
  if (document.activeElement !== $('#music-playlist')) $('#music-playlist').value = st.music.playlist?.id ?? '';
  if (document.activeElement !== $('#ann-playlist')) $('#ann-playlist').value = st.announcements.playlist?.id ?? '';
  $('#music-shuffle').classList.toggle('on', !!st.music.playlist?.shuffle);
  $('#music-repeat').classList.toggle('on', !!st.music.playlist?.repeat);
  renderVolume();
  renderNextEvent();

  // Music deck
  const musicOn = st.on_air === 'music';
  $('#deck-music').classList.toggle('live', musicOn);
  const mc = st.music.current;
  $('#music-title').textContent = mc ? mc.title : (st.music.playlist ? 'Ready' : 'No playlist loaded');
  $('#music-artist').textContent = mc ? (mc.artist || '') : '';
  if (st.on_air === 'announcement') $('#music-artist').textContent = 'Paused for announcement…';

  const up = st.up_next;
  $('#up-next').textContent = up
    ? `Up next: ${st.up_next_source === 'announcement' ? '📢 ' : ''}${trackLabel(up)}`
    : (st.music.playlist && !st.music.count ? 'This playlist is empty — add songs in Library or Playlists.' : '');

  // Announcement deck
  const ann = st.announcements;
  const annOn = st.on_air === 'announcement';
  $('#deck-ann').classList.toggle('live', annOn);
  $('#ann-title').textContent = annOn && ann.current ? ann.current.title : (ann.playlist ? 'Waiting' : 'No announcement playlist');
  let sub = '';
  if (!annOn && ann.playlist) {
    if (!ann.rule?.enabled) sub = 'Rotation is off — use Play now';
    else if (!ann.count) sub = 'Playlist is empty';
    else sub = ann.songs_until === 0 ? 'Plays after this song' : `Next one in ${ann.songs_until} song${ann.songs_until === 1 ? '' : 's'}`;
  } else if (annOn && ann.current) sub = ann.current.artist || '';
  $('#ann-sub').textContent = sub;
  $('#ann-next-label').textContent = ann.next ? `Next announcement: ${trackLabel(ann.next)}` : '';
  const rule = ann.rule;
  $('#ann-rule').classList.toggle('hidden', !rule);
  if (rule) {
    $('#rule-enabled').checked = rule.enabled;
    if (document.activeElement !== $('#rule-every')) $('#rule-every').value = rule.every_n;
    if (document.activeElement !== $('#rule-row')) $('#rule-row').value = rule.in_a_row;
  }

  renderQueue('music', '#music-queue', st.music.playlist?.id, mc?.index, st.music.next?.index);
  renderQueue('announcement', '#ann-queue', ann.playlist?.id, annOn ? ann.current?.index : null, ann.next?.index);
  tickProgress();
}

async function renderQueue(source, sel, pid, curIdx, nextIdx) {
  const key = `${pid}|${curIdx}|${nextIdx}|${S.plVersion}`;
  const list = $(sel);
  if (!pid) { list.replaceChildren(); queueKeys[source] = ''; return; }
  const tracks = await playlistTracks(pid);
  if (queueKeys[source] === key && list.childElementCount) return;
  queueKeys[source] = key;
  if (!tracks.length) {
    list.replaceChildren(h('li', { class: 'empty' }, 'Empty playlist'));
    return;
  }
  list.replaceChildren(...tracks.map((t, i) => h('li', {
    class: (i === curIdx ? 'current' : '') + (i === nextIdx ? ' next' : ''),
    title: source === 'music' ? 'Click to play now' : 'Click to play this announcement now',
    onclick: () => act(() => api('POST', '/api/player-jump', { source, index: i })),
  }, h('span', { class: 'n' }, i + 1), h('span', { class: 't' }, trackLabel(t)), h('span', { class: 'd' }, fmt(t.duration)))));
  const cur = list.querySelector('.current');
  if (cur) cur.scrollIntoView({ block: 'nearest' });
}

function tickProgress() {
  const st = S.state;
  if (!st) return;
  let pos = st.position || 0;
  if (st.state === 'playing') pos += (performance.now() - S.posAt) / 1000;
  const dur = st.duration || 0;
  if (dur) pos = Math.min(pos, dur);
  for (const src of ['music', 'ann']) {
    const on = st.on_air === (src === 'music' ? 'music' : 'announcement');
    const cur = src === 'music' ? st.music.current : st.announcements.current;
    const d = on ? dur : (cur?.duration || 0);
    const p = on ? pos : 0;
    $(`#${src}-progress .bar`).style.width = d ? `${(100 * p) / d}%` : '0';
    $(`#${src}-elapsed`).textContent = fmt(p);
    $(`#${src}-remaining`).textContent = d ? '-' + fmt(d - p) : '–:––';
  }
}

// transport wiring
$('#btn-prev').innerHTML = ICONS.prev;
$('#btn-next').innerHTML = ICONS.next;
$('#btn-stop').innerHTML = ICONS.stop;
$('#btn-play').innerHTML = ICONS.play;
$('#ann-prev').innerHTML = ICONS.prev;
$('#ann-next').innerHTML = ICONS.next;
$('.vol-icon').innerHTML = ICONS.vol;
$('#btn-play').onclick = () => act(() => api('POST', '/api/player/toggle'));
$('#btn-stop').onclick = () => act(() => api('POST', '/api/player/stop'));
$('#btn-next').onclick = () => act(() => api('POST', '/api/player/next'));
$('#btn-prev').onclick = () => act(() => api('POST', '/api/player/prev'));
$('#ann-now').onclick = () => act(() => api('POST', '/api/announce/play-now'));
$('#ann-next').onclick = () => act(() => api('POST', '/api/announce/next'));
$('#ann-prev').onclick = () => act(() => api('POST', '/api/announce/prev'));

let volTimer = null;
$('#volume').addEventListener('input', (e) => {
  $('#volume-val').textContent = e.target.value;
  clearTimeout(volTimer);
  volTimer = setTimeout(() => act(() => api('POST', '/api/player-volume', { volume: +e.target.value })), 120);
});

for (const [sel, src] of [['#music-progress', 'music'], ['#ann-progress', 'announcement']]) {
  $(sel).addEventListener('click', (e) => {
    const st = S.state;
    if (!st || st.on_air !== src || !st.duration) return;
    const r = e.currentTarget.getBoundingClientRect();
    const position = ((e.clientX - r.left) / r.width) * st.duration;
    act(() => api('POST', '/api/player-seek', { position }));
  });
}

$('#music-playlist').addEventListener('change', (e) => {
  const v = e.target.value ? +e.target.value : null;
  act(() => api('POST', '/api/player-select', { source: 'music', playlist_id: v }));
});
$('#ann-playlist').addEventListener('change', (e) => {
  const v = e.target.value ? +e.target.value : null;
  act(() => api('POST', '/api/player-select', { source: 'announcement', playlist_id: v }));
});
for (const key of ['shuffle', 'repeat']) {
  $('#music-' + key).addEventListener('click', () => {
    const pl = S.state?.music.playlist;
    if (!pl) return toast('Load a music playlist first', true);
    act(() => api('PUT', `/api/playlists/${pl.id}`, { [key]: !pl[key] }));
  });
}

function saveRule(patch) {
  const pl = S.state?.announcements.playlist;
  if (!pl) return;
  act(() => api('PUT', `/api/playlists/${pl.id}/rule`, patch));
}
$('#rule-enabled').addEventListener('change', (e) => saveRule({ enabled: e.target.checked }));
$('#rule-every').addEventListener('change', (e) => saveRule({ every_n: +e.target.value }));
$('#rule-row').addEventListener('change', (e) => saveRule({ in_a_row: +e.target.value }));

$('#set-load').addEventListener('click', () => {
  const v = $('#set-select').value;
  if (!v) return toast('Pick a set to load', true);
  act(() => api('POST', `/api/sets/${v}/activate`, { immediate: true }), 'Set loaded');
});
$('#set-save').addEventListener('click', async () => {
  const st = S.state;
  if (!st?.music.playlist) return toast('Load a music playlist first', true);
  const vals = await dialog('Save as set', [
    { name: 'name', label: 'Set name', required: true },
  ]);
  if (!vals) return;
  await act(() => api('POST', '/api/sets', {
    name: vals.name, music_playlist_id: st.music.playlist.id,
    announcement_playlist_id: st.announcements.playlist?.id ?? null,
  }), 'Set saved');
});

// -------------------------------------------------------------- listen in
const live = $('#live-audio');
function startListening() {
  S.listening = true;
  $('#listen-btn').classList.add('on');
  $('#listen-btn').textContent = 'Listening…';
  live.src = '/stream/live.mp3?t=' + Date.now();
  live.play().catch(() => {});
}
function stopListening() {
  S.listening = false;
  $('#listen-btn').classList.remove('on');
  $('#listen-btn').textContent = 'Listen in';
  live.pause();
  live.removeAttribute('src');
  live.load();
}
$('#listen-btn').addEventListener('click', () => (S.listening ? stopListening() : startListening()));
live.addEventListener('error', () => {
  if (!S.listening) return;
  stopListening();
  toast('Listen-in stream is not available (see Settings → Storage for details)', true);
});

// ---------------------------------------------------------------- preview
const pv = $('#preview-audio');
function preview(track) {
  if (S.listening) { S.resumeListen = true; stopListening(); }
  $('#preview').classList.remove('hidden');
  $('#preview-title').textContent = trackLabel(track);
  pv.src = `/api/tracks/${track.id}/file`;
  pv.play().catch(() => {});
}
function closePreview() {
  pv.pause();
  pv.removeAttribute('src');
  pv.load();
  $('#preview').classList.add('hidden');
  if (S.resumeListen) { S.resumeListen = false; startListening(); }
}
$('#preview-close').addEventListener('click', closePreview);
pv.addEventListener('ended', closePreview);

// ----------------------------------------------------------------- dialog
function dialog(title, fields, okLabel = 'Save') {
  return new Promise((resolve) => {
    const dlg = $('#dialog');
    const form = $('#dialog-form');
    const inputs = {};
    const rows = fields.map((f) => {
      let input;
      if (f.type === 'select') {
        input = h('select', { name: f.name }, ...f.options.map(([v, l]) => h('option', { value: v }, l)));
        input.value = f.value ?? f.options[0]?.[0] ?? '';
      } else if (f.type === 'checkbox') {
        input = h('input', { type: 'checkbox', name: f.name, checked: !!f.value });
      } else if (f.type === 'days') {
        input = h('div', { class: 'days' }, ...DAYS.map((d, i) => h('label', {},
          h('input', { type: 'checkbox', value: i, checked: !!(f.value & (1 << i)) }), h('span', {}, d))));
      } else {
        input = h('input', { type: f.type || 'text', name: f.name, value: f.value ?? '', required: f.required,
          min: f.min, max: f.max, step: f.step, placeholder: f.placeholder });
      }
      inputs[f.name] = input;
      const row = f.type === 'checkbox'
        ? h('label', { class: 'switch-row' }, h('span', {}, input, ' ', f.label))
        : h('label', {}, f.label, input);
      if (f.hint) row.append(h('span', { class: 'muted small' }, f.hint));
      return { f, row };
    });
    const values = () => {
      const out = {};
      for (const { f } of rows) {
        const el = inputs[f.name];
        if (f.type === 'checkbox') out[f.name] = el.checked;
        else if (f.type === 'days') out[f.name] = $$('input', el).reduce((m, c) => m | (c.checked ? 1 << +c.value : 0), 0);
        else out[f.name] = el.value;
      }
      return out;
    };
    const refresh = () => {
      const v = values();
      for (const { f, row } of rows) {
        const show = !f.show || f.show(v);
        row.classList.toggle('hidden', !show);
        const el = inputs[f.name];
        if ('required' in el) el.required = show && !!f.required;
      }
    };
    form.replaceChildren(
      h('h3', {}, title),
      ...rows.map((r) => r.row),
      h('div', { class: 'actions' },
        h('button', { class: 'btn ghost', value: 'cancel', formnovalidate: true }, 'Cancel'),
        h('button', { class: 'btn primary', value: 'ok' }, okLabel)),
    );
    form.oninput = refresh;
    form.onchange = refresh;
    refresh();
    dlg.returnValue = '';
    dlg.onclose = () => resolve(dlg.returnValue === 'ok' ? values() : null);
    dlg.showModal();
  });
}
async function confirmBox(text, okLabel = 'Delete') {
  return !!(await dialog(text, [], okLabel));
}

// ---------------------------------------------------------------- library
$$('#lib-kind button').forEach((b) => b.addEventListener('click', () => {
  S.lib.kind = b.dataset.kind;
  S.lib.folder = '';
  $$('#lib-kind button').forEach((x) => x.classList.toggle('active', x === b));
  loadLibrary();
}));

async function loadLibrary() {
  const { kind } = S.lib;
  const [folders, tracks] = await Promise.all([
    api('GET', `/api/library/${kind}/folders`),
    api('GET', `/api/library/${kind}/tracks?` + new URLSearchParams({ folder: S.lib.folder, q: $('#lib-search').value })),
  ]);
  S.lib.folders = folders;
  if (!folders.some((f) => f.path === S.lib.folder)) S.lib.folder = '';
  S.lib.tracks = tracks;
  S.lib.selected = new Set([...S.lib.selected].filter((id) => tracks.some((t) => t.id === id)));
  renderLibrary();
}

function renderLibrary() {
  const { kind, folder, folders, tracks } = S.lib;
  $('#folder-list').replaceChildren(...folders.map((f) => {
    const depth = f.path ? f.path.split('/').length : 0;
    const name = f.path ? f.path.split('/').pop() : `(${KIND_LABEL[kind]} root)`;
    return h('li', {
      class: f.path === folder ? 'active' : '', style: `padding-left:${0.6 + depth * 0.9}rem`,
      onclick: () => { S.lib.folder = f.path; S.lib.selected.clear(); loadLibrary(); },
    }, h('span', {}, name), h('span', { class: 'count' }, f.count));
  }));
  const share = kind === 'music' ? 'music' : 'announcements';
  $('#samba-hint').textContent = `Tip: you can also copy files to \\\\${location.hostname}\\${share} from Windows or a Mac (smb://${location.hostname}/${share}).`;
  $('#drop-target').textContent = `Uploads go to: ${KIND_LABEL[kind]} / ${folder || '(root)'}`;
  $('#folder-delete').classList.toggle('hidden', !folder);
  renderAddTarget();

  const body = $('#lib-tracks');
  if (!tracks.length) {
    body.replaceChildren(h('tr', {}, h('td', { colspan: 6, class: 'muted' }, 'No files here yet — drop some above.')));
  } else {
    body.replaceChildren(...tracks.map((t) => h('tr', {},
      h('td', { class: 'chk' }, h('input', {
        type: 'checkbox', checked: S.lib.selected.has(t.id),
        onchange: (e) => e.target.checked ? S.lib.selected.add(t.id) : S.lib.selected.delete(t.id),
      })),
      h('td', {}, h('button', { class: 'rowbtn', title: 'Preview in this browser', html: ICONS.play, onclick: () => preview(t) })),
      h('td', { title: t.relpath }, t.title),
      h('td', { class: 'muted' }, t.artist || ''),
      h('td', { class: 'num muted' }, fmt(t.duration)),
      h('td', { class: 'num' },
        h('button', { class: 'rowbtn', title: 'Add to the selected playlist', html: ICONS.plus, onclick: () => addToTarget([t.id]) }),
        h('button', { class: 'rowbtn del', title: 'Delete file', html: ICONS.trash, onclick: async () => {
          if (await confirmBox(`Delete "${t.title}" from disk?`)) act(() => api('DELETE', `/api/tracks/${t.id}`), 'Deleted').then(loadLibrary);
        } })),
    )));
  }
  $('#lib-check-all').checked = tracks.length > 0 && tracks.every((t) => S.lib.selected.has(t.id));
}

function renderAddTarget() {
  const el = $('#lib-add-target');
  const cur = el.value;
  const manual = playlistsOf(S.lib.kind).filter((p) => p.type === 'manual');
  el.replaceChildren(h('option', { value: '' }, manual.length ? 'Add to playlist…' : 'No manual playlists yet'),
    ...manual.map((p) => h('option', { value: p.id }, p.name)));
  el.value = manual.some((p) => String(p.id) === cur) ? cur : '';
}

async function addToTarget(ids) {
  const pid = $('#lib-add-target').value;
  if (!pid) return toast('Choose a playlist in the "Add to playlist…" box first', true);
  if (!ids.length) return toast('Nothing selected', true);
  await act(() => api('POST', `/api/playlists/${pid}/items`, { track_ids: ids }), `Added ${ids.length} track${ids.length > 1 ? 's' : ''}`);
}

$('#lib-add-selected').addEventListener('click', () => addToTarget(S.lib.tracks.filter((t) => S.lib.selected.has(t.id)).map((t) => t.id)));
$('#lib-check-all').addEventListener('change', (e) => {
  S.lib.selected = e.target.checked ? new Set(S.lib.tracks.map((t) => t.id)) : new Set();
  renderLibrary();
});
let searchTimer;
$('#lib-search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadLibrary, 250); });

$('#folder-new').addEventListener('click', async () => {
  const v = await dialog(`New ${KIND_LABEL[S.lib.kind].toLowerCase()} folder`, [
    { name: 'name', label: 'Folder name', required: true,
      hint: S.lib.folder ? `Created inside "${S.lib.folder}"` : 'Created at the top level' },
  ], 'Create');
  if (!v) return;
  const path = (S.lib.folder ? S.lib.folder + '/' : '') + v.name;
  const r = await act(() => api('POST', `/api/library/${S.lib.kind}/folders`, { path }));
  if (r) { S.lib.folder = r.path; loadLibrary(); }
});
$('#folder-delete').addEventListener('click', async () => {
  const f = S.lib.folders.find((x) => x.path === S.lib.folder);
  if (!f) return;
  if (!(await confirmBox(`Delete folder "${f.path}" and everything in it?`))) return;
  const r = await act(() => api('DELETE', `/api/library/${S.lib.kind}/folders?` + new URLSearchParams({ path: f.path, force: true })), 'Folder deleted');
  if (r) { S.lib.folder = ''; loadLibrary(); }
});
$('#lib-auto').addEventListener('click', async () => {
  const folder = S.lib.folder;
  const v = await dialog('Create auto playlist', [
    { name: 'name', label: 'Playlist name', value: folder ? folder.split('/').pop() : `All ${KIND_LABEL[S.lib.kind].toLowerCase()}`, required: true,
      hint: `Plays every file in ${folder ? `"${folder}" (and its subfolders)` : 'the whole library'}, and picks up new files automatically.` },
    { name: 'shuffle', label: 'Shuffle', type: 'checkbox', value: S.lib.kind === 'music' },
  ], 'Create');
  if (!v) return;
  await act(() => api('POST', '/api/playlists', { name: v.name, kind: S.lib.kind, type: 'auto', auto_folder: folder, shuffle: v.shuffle }), 'Auto playlist created');
});

// uploads
const dz = $('#dropzone');
['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add('over'); }));
['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, () => dz.classList.remove('over')));
dz.addEventListener('drop', (e) => { e.preventDefault(); uploadFiles([...e.dataTransfer.files]); });
$('#file-input').addEventListener('change', (e) => { uploadFiles([...e.target.files]); e.target.value = ''; });
// Dropping a file anywhere else should not navigate away from the app.
window.addEventListener('dragover', (e) => e.preventDefault());
window.addEventListener('drop', (e) => e.preventDefault());

async function uploadFiles(files) {
  if (!files.length) return;
  if (S.tab !== 'library') showTab('library');
  const { kind, folder } = S.lib;
  const list = $('#upload-list');
  const queue = files.map((file) => {
    const bar = h('progress', { max: 100, value: 0 });
    const status = h('span', { class: 'muted' }, 'waiting');
    const row = h('div', { class: 'upl' }, h('span', { class: 'name' }, file.name), bar, status);
    list.append(row);
    return { file, bar, status, row };
  });
  let ok = 0;
  const worker = async () => {
    while (queue.length) {
      const job = queue.shift();
      try {
        const res = await uploadOne(kind, folder, job);
        if (res.errors?.length) throw new Error(res.errors[0].error);
        job.status.textContent = 'done';
        ok++;
        setTimeout(() => job.row.remove(), 2500);
      } catch (e) {
        job.status.textContent = e.message;
        job.status.className = 'error';
      }
    }
  };
  await Promise.all([worker(), worker()]);
  if (ok) toast(`Uploaded ${ok} file${ok > 1 ? 's' : ''}`);
  loadLibrary();
}

function uploadOne(kind, folder, job) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `/api/library/${kind}/upload?` + new URLSearchParams({ folder }));
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) job.bar.value = (100 * e.loaded) / e.total; };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status === 200) resolve(data);
      else reject(new Error(data?.detail || `HTTP ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error('network error'));
    job.status.textContent = 'uploading';
    const fd = new FormData();
    fd.append('files', job.file);
    xhr.send(fd);
  });
}

// --------------------------------------------------------------- playlists
function renderPlaylistLists() {
  for (const kind of ['music', 'announcement']) {
    const pls = playlistsOf(kind);
    $('#pl-list-' + kind).replaceChildren(...(pls.length ? pls.map((p) => h('li', {
      class: p.id === S.editorPid ? 'active' : '',
      onclick: () => { S.editorPid = p.id; renderPlaylistLists(); renderEditor(); },
    }, h('span', {}, p.name, p.type === 'auto' ? h('span', { class: 'muted small' }, ' · auto') : ''), h('span', { class: 'count' }, p.count)))
      : [h('li', { class: 'muted' }, 'None yet')]));
  }
}

$('#pl-new').addEventListener('click', async () => {
  const [mf, af] = await Promise.all([api('GET', '/api/library/music/folders'), api('GET', '/api/library/announcement/folders')]);
  const folderOpts = (fs) => fs.map((f) => [f.path, f.path || '(everything)']);
  const v = await dialog('New playlist', [
    { name: 'name', label: 'Name', required: true },
    { name: 'kind', label: 'For', type: 'select', options: [['music', 'Music player'], ['announcement', 'Announcements player']] },
    { name: 'type', label: 'Type', type: 'select', options: [['manual', 'Manual – pick tracks yourself'], ['auto', 'Auto – every file in a folder']] },
    { name: 'mfolder', label: 'Folder', type: 'select', options: folderOpts(mf), show: (x) => x.type === 'auto' && x.kind === 'music' },
    { name: 'afolder', label: 'Folder', type: 'select', options: folderOpts(af), show: (x) => x.type === 'auto' && x.kind === 'announcement' },
    { name: 'shuffle', label: 'Shuffle', type: 'checkbox' },
  ], 'Create');
  if (!v) return;
  const pl = await act(() => api('POST', '/api/playlists', {
    name: v.name, kind: v.kind, type: v.type, shuffle: v.shuffle,
    auto_folder: v.type === 'auto' ? (v.kind === 'music' ? v.mfolder : v.afolder) : null,
  }));
  if (pl) { S.editorPid = pl.id; await loadPlaylists(); renderEditor(); }
});

let editorSeq = 0;
async function renderEditor() {
  const box = $('#pl-editor');
  const pid = S.editorPid;
  if (!pid) { box.replaceChildren(h('p', { class: 'muted' }, 'Select or create a playlist.')); return; }
  const seq = ++editorSeq;
  let pl;
  try { pl = await api('GET', `/api/playlists/${pid}`); } catch {
    S.editorPid = null;
    box.replaceChildren(h('p', { class: 'muted' }, 'Select or create a playlist.'));
    return;
  }
  const folders = pl.type === 'auto' ? await api('GET', `/api/library/${pl.kind}/folders`) : [];
  if (seq !== editorSeq) return;
  const put = (patch, msg) => act(() => api('PUT', `/api/playlists/${pid}`, patch), msg);

  const nameIn = h('input', { value: pl.name, class: 'grow' });
  const head = h('div', { class: 'form-row' },
    nameIn,
    h('button', { class: 'btn', onclick: () => put({ name: nameIn.value }, 'Renamed').then(loadPlaylists) }, 'Rename'),
    h('button', { class: 'btn primary', onclick: () => act(() => api('POST', '/api/player-select', { source: pl.kind, playlist_id: pid }), 'Loaded into player') }, 'Load in player'),
    h('button', { class: 'btn danger ghost', onclick: async () => {
      if (!(await confirmBox(`Delete playlist "${pl.name}"? (Files are kept.)`))) return;
      await act(() => api('DELETE', `/api/playlists/${pid}`), 'Playlist deleted');
      S.editorPid = null; loadPlaylists(); renderEditor();
    } }, 'Delete'));

  const opts = h('div', { class: 'form-row' },
    h('span', { class: 'chip' }, `${KIND_LABEL[pl.kind]} · ${pl.type === 'auto' ? 'auto' : 'manual'}`),
    h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: pl.shuffle, onchange: (e) => put({ shuffle: e.target.checked }) }), h('span'), 'Shuffle'),
    h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: pl.repeat, onchange: (e) => put({ repeat: e.target.checked }) }), h('span'), 'Repeat'),
  );
  if (pl.type === 'auto') {
    const sel = h('select', { onchange: (e) => put({ auto_folder: e.target.value }, 'Folder changed') },
      ...folders.map((f) => h('option', { value: f.path }, f.path || '(everything)')));
    sel.value = pl.auto_folder || '';
    opts.append(h('label', {}, 'Folder', sel));
  }
  const parts = [h('h3', {}, 'Edit playlist'), head, opts];

  if (pl.kind === 'announcement') {
    const r = pl.rule;
    const saveR = (patch) => act(() => api('PUT', `/api/playlists/${pid}/rule`, patch));
    parts.push(h('div', { class: 'rule' },
      h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: r.enabled, onchange: (e) => saveR({ enabled: e.target.checked }) }), h('span'), 'Rotation on'),
      h('label', {}, 'Every', h('input', { type: 'number', min: 1, max: 1000, value: r.every_n, onchange: (e) => saveR({ every_n: +e.target.value }) }), 'songs'),
      h('label', {}, 'play', h('input', { type: 'number', min: 1, max: 50, value: r.in_a_row, onchange: (e) => saveR({ in_a_row: +e.target.value }) }), 'in a row'),
    ));
  }

  const total = pl.tracks.reduce((s, t) => s + (t.duration || 0), 0);
  parts.push(h('div', { class: 'muted small' }, `${pl.tracks.length} tracks · ${fmt(total)}`));

  const list = h('ul', { class: 'editlist' });
  let order = pl.tracks.map((t) => t.id);
  const saveOrder = () => act(() => api('PUT', `/api/playlists/${pid}/items`, { track_ids: order }));
  pl.tracks.forEach((t, i) => {
    const li = h('li', { draggable: pl.type === 'manual' ? 'true' : null, 'data-i': i },
      pl.type === 'manual' ? h('span', { class: 'grip', title: 'Drag to reorder' }, '⋮⋮') : null,
      h('button', { class: 'rowbtn', title: 'Preview', html: ICONS.play, onclick: () => preview(t) }),
      h('span', { class: 't' }, trackLabel(t)),
      h('span', { class: 'muted small' }, fmt(t.duration)),
      pl.type === 'manual' ? h('button', { class: 'rowbtn del', title: 'Remove from playlist', html: ICONS.close, onclick: () => {
        order.splice(+li.dataset.i, 1);
        saveOrder();
      } }) : null);
    list.append(li);
  });
  if (pl.type === 'manual') enableDragSort(list, (from, to) => {
    const [moved] = order.splice(from, 1);
    order.splice(to > from ? to - 1 : to, 0, moved);
    saveOrder();
  });
  if (!pl.tracks.length) list.append(h('li', { class: 'muted' }, pl.type === 'auto' ? 'No files in this folder yet.' : 'No tracks yet — add some below or from the Library tab.'));
  parts.push(list);
  if (pl.type === 'manual') parts.push(trackPicker(pl));
  box.replaceChildren(...parts);
}

function enableDragSort(list, onMove) {
  let from = null;
  list.addEventListener('dragstart', (e) => {
    const li = e.target.closest('li');
    from = +li.dataset.i;
    li.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(from));
  });
  list.addEventListener('dragend', (e) => { e.target.closest('li')?.classList.remove('dragging'); });
  list.addEventListener('dragover', (e) => {
    if (from === null) return;
    e.preventDefault();
    e.stopPropagation();
    $$('li', list).forEach((l) => l.classList.remove('drop-before'));
    e.target.closest('li')?.classList.add('drop-before');
  });
  list.addEventListener('drop', (e) => {
    if (from === null) return;
    e.preventDefault();
    e.stopPropagation();
    const li = e.target.closest('li');
    const to = li ? +li.dataset.i : list.children.length;
    $$('li', list).forEach((l) => l.classList.remove('drop-before'));
    if (to !== from && to !== from + 1) onMove(from, to);
    from = null;
  });
}

function trackPicker(pl) {
  const results = h('div', { class: 'results' });
  const q = h('input', { type: 'search', placeholder: `Search ${KIND_LABEL[pl.kind].toLowerCase()} library…`, class: 'grow' });
  let found = [];
  const run = async () => {
    found = await api('GET', `/api/library/${pl.kind}/tracks?` + new URLSearchParams({ q: q.value }));
    results.replaceChildren(h('table', { class: 'picktable' }, h('tbody', {}, ...found.slice(0, 300).map((t) => h('tr', {},
      h('td', {}, h('button', { class: 'rowbtn', title: 'Add', html: ICONS.plus, onclick: () => act(() => api('POST', `/api/playlists/${pl.id}/items`, { track_ids: [t.id] })) })),
      h('td', {}, h('button', { class: 'rowbtn', title: 'Preview', html: ICONS.play, onclick: () => preview(t) })),
      h('td', { title: t.relpath }, t.title),
      h('td', { class: 'muted' }, t.folder || ''),
      h('td', { class: 'num muted' }, fmt(t.duration)))))));
  };
  let tm;
  q.addEventListener('input', () => { clearTimeout(tm); tm = setTimeout(run, 250); });
  run();
  return h('div', { class: 'picker' },
    h('div', { class: 'form-row' }, h('strong', {}, 'Add tracks'), q,
      h('button', { class: 'btn small', onclick: () => found.length && act(() => api('POST', `/api/playlists/${pl.id}/items`, { track_ids: found.map((t) => t.id) }), `Added ${found.length}`) }, 'Add all shown')),
    results);
}

// -------------------------------------------------------------------- sets
function renderSets() {
  const box = $('#set-list');
  if (!S.sets.length) { box.replaceChildren(h('p', { class: 'muted' }, 'No sets yet.')); return; }
  const plSelect = (kind, value) => {
    const s = h('select', {}, h('option', { value: '' }, kind === 'music' ? '— none —' : '— no announcements —'),
      ...playlistsOf(kind).map((p) => h('option', { value: p.id }, p.name)));
    s.value = value ?? '';
    return s;
  };
  box.replaceChildren(...S.sets.map((s) => {
    const name = h('input', { value: s.name });
    const m = plSelect('music', s.music_playlist_id);
    const a = plSelect('announcement', s.announcement_playlist_id);
    return h('div', { class: 'set-item' + (S.state?.active_set_id === s.id ? ' active' : '') },
      h('label', {}, 'Name', name),
      h('label', {}, 'Music playlist', m),
      h('label', {}, 'Announcement playlist', a),
      h('div', { class: 'row' },
        h('button', { class: 'btn small primary', onclick: () => act(() => api('POST', `/api/sets/${s.id}/activate`, { immediate: true }), 'Set loaded') }, 'Load now'),
        h('button', { class: 'btn small', onclick: () => act(() => api('PUT', `/api/sets/${s.id}`, {
          name: name.value, music_playlist_id: m.value ? +m.value : null, announcement_playlist_id: a.value ? +a.value : null,
        }), 'Set saved') }, 'Save'),
        h('button', { class: 'btn small danger ghost', onclick: async () => {
          if (await confirmBox(`Delete set "${s.name}"?`)) act(() => api('DELETE', `/api/sets/${s.id}`), 'Set deleted');
        } }, 'Delete')));
  }));
}

$('#set-new').addEventListener('click', async () => {
  const v = await dialog('New set', [
    { name: 'name', label: 'Name', required: true },
    { name: 'music', label: 'Music playlist', type: 'select', options: [['', '— none —'], ...playlistsOf('music').map((p) => [p.id, p.name])] },
    { name: 'ann', label: 'Announcement playlist', type: 'select', options: [['', '— none —'], ...playlistsOf('announcement').map((p) => [p.id, p.name])] },
  ], 'Create');
  if (!v) return;
  act(() => api('POST', '/api/sets', { name: v.name, music_playlist_id: v.music ? +v.music : null, announcement_playlist_id: v.ann ? +v.ann : null }), 'Set created');
});

// ---------------------------------------------------------------- schedule
const ACTIONS = [
  ['start', 'Start playing'], ['stop', 'Stop playing'], ['activate_set', 'Switch to set'],
  ['set_volume', 'Set volume'], ['announcements_on', 'Announcements on'], ['announcements_off', 'Announcements off'],
];
const actionLabel = Object.fromEntries(ACTIONS);

function daysText(r) {
  if (r.date) return new Date(r.date + 'T12:00:00Z').toLocaleDateString(undefined, { weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' });
  if (r.days_mask === 127) return 'Every day';
  if (r.days_mask === 31) return 'Weekdays';
  if (r.days_mask === 96) return 'Weekends';
  return DAYS.filter((_, i) => r.days_mask & (1 << i)).join(' ');
}
function ruleText(r) {
  const setName = S.sets.find((s) => s.id === r.set_id)?.name;
  let t = actionLabel[r.action] || r.action;
  if (r.action === 'start' && setName) t += ` with “${setName}”`;
  if (r.action === 'activate_set') t += ` “${setName ?? '?'}”`;
  if (r.action === 'set_volume') t += ` ${r.volume}%` + (r.fade_s ? ` (over ${r.fade_s}s)` : '');
  return t + (r.name ? ` — ${r.name}` : '');
}

async function loadSchedule() {
  const [rules, up, time] = await Promise.all([
    api('GET', '/api/schedules'), api('GET', '/api/schedules/upcoming'), api('GET', '/api/settings/time'),
  ]);
  S.boxToday = time.now.slice(0, 10);
  const sync = time.synced ? 'clock synced ✓' : time.synced === false ? '⚠ clock not synced yet' : '';
  $('#sched-clock').textContent = `Box time: ${time.now.slice(0, 16).replace('T', ' ')} (${time.timezone}) ${sync ? '· ' + sync : ''}`;
  $('#sched-rules').replaceChildren(...(rules.length ? rules.map((r) => h('tr', { class: r.enabled ? '' : 'disabled' },
    h('td', {}, h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: r.enabled, onchange: (e) => act(() => api('PUT', `/api/schedules/${r.id}`, { ...r, enabled: e.target.checked })) }), h('span'))),
    h('td', {}, h('strong', {}, r.time)),
    h('td', {}, daysText(r)),
    h('td', {}, ruleText(r)),
    h('td', { class: 'num' },
      h('button', { class: 'btn small ghost', onclick: () => editRule(r) }, 'Edit'),
      h('button', { class: 'btn small ghost', title: 'Do this action now', onclick: () => act(() => api('POST', `/api/schedules/${r.id}/run-now`), 'Done') }, 'Run now'),
      h('button', { class: 'rowbtn del', title: 'Delete', html: ICONS.trash, onclick: async () => {
        if (await confirmBox('Delete this schedule rule?')) act(() => api('DELETE', `/api/schedules/${r.id}`));
      } })),
  )) : [h('tr', {}, h('td', { colspan: 5, class: 'muted' }, 'No rules yet. Add one to start and stop the music automatically.'))]));

  const byDay = {};
  for (const e of up) (byDay[e.time.slice(0, 10)] ||= []).push(e);
  const days = Object.keys(byDay);
  $('#sched-upcoming').replaceChildren(...(days.length ? days.map((d) => h('div', { class: 'upday' },
    h('h4', { class: 'muted' }, d === S.boxToday ? 'Today' : new Date(d + 'T12:00:00Z').toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric', timeZone: 'UTC' })),
    ...byDay[d].map((e) => h('div', {}, h('span', { class: 'time' }, e.time.slice(11, 16)), h('span', {}, e.label + (e.name ? ` — ${e.name}` : ''))))))
    : [h('p', { class: 'muted' }, 'Nothing scheduled.')]));
}

async function editRule(r) {
  const setOpts = S.sets.map((s) => [s.id, s.name]);
  const v = await dialog(r ? 'Edit rule' : 'New schedule rule', [
    { name: 'action', label: 'Action', type: 'select', options: ACTIONS, value: r?.action ?? 'start' },
    { name: 'time', label: 'Time', type: 'time', value: r?.time ?? '08:00', required: true },
    { name: 'repeat', label: 'Repeat', type: 'select', options: [['weekly', 'On these days'], ['once', 'Once, on a date']], value: r?.date ? 'once' : 'weekly' },
    { name: 'days_mask', label: 'Days', type: 'days', value: r?.days_mask ?? 127, show: (x) => x.repeat === 'weekly' },
    { name: 'date', label: 'Date', type: 'date', value: r?.date ?? '', required: true, show: (x) => x.repeat === 'once' },
    { name: 'set_id', label: 'Set', type: 'select', options: [['', '— keep current —'], ...setOpts], value: r?.set_id ?? '', show: (x) => x.action === 'start' },
    { name: 'set_id2', label: 'Set', type: 'select', options: setOpts.length ? setOpts : [['', 'Create a set first']], value: r?.set_id ?? '', show: (x) => x.action === 'activate_set' },
    { name: 'volume', label: 'Volume (0–100)', type: 'number', min: 0, max: 100, value: r?.volume ?? 60, required: true, show: (x) => x.action === 'set_volume' },
    { name: 'fade_s', label: 'Fade over (seconds)', type: 'number', min: 0, max: 600, value: r?.fade_s ?? 0, show: (x) => x.action === 'set_volume' },
    { name: 'name', label: 'Note (optional)', value: r?.name ?? '' },
  ]);
  if (!v) return;
  const body = {
    name: v.name, enabled: r ? r.enabled : true, action: v.action, time: v.time,
    days_mask: v.repeat === 'weekly' ? v.days_mask : 127, date: v.repeat === 'once' ? v.date : null,
    set_id: v.action === 'start' ? (v.set_id || null) : v.action === 'activate_set' ? (v.set_id2 || null) : null,
    volume: v.action === 'set_volume' ? +v.volume : null, fade_s: v.action === 'set_volume' ? +v.fade_s : 0,
  };
  await act(() => (r ? api('PUT', `/api/schedules/${r.id}`, body) : api('POST', '/api/schedules', body)), 'Schedule saved');
}
$('#sched-new').addEventListener('click', () => editRule(null));

// ---------------------------------------------------------------- settings
let tzLoaded = false;
async function loadSettings() {
  const [s, t] = await Promise.all([api('GET', '/api/settings'), api('GET', '/api/settings/time')]);
  $('#set-crossfade').value = s.crossfade;
  applyTheme(s.theme);
  if (!tzLoaded) {
    $('#tz-list').replaceChildren(...t.timezones.map((z) => h('option', { value: z })));
    tzLoaded = true;
  }
  $('#set-tz').value = t.timezone;
  $('#set-ntp').value = t.ntp_servers.join(', ');
  renderTimeStatus(t);
  $('#storage').replaceChildren(s.listen_error ? h('p', { class: 'error small' }, 'Listen-in: ' + s.listen_error) : '');
  loadStorage();
  loadAudio();
  loadNetwork();
  $('#about').textContent = `waveDJ ${s.version} — Wireless Automated Voice & Entertainment DJ · media folder ${s.media_dir}`;
}
const gb = (b) => (b / 1e9).toFixed(b > 1e10 ? 0 : 1) + ' GB';
function renderTimeStatus(t) {
  const sync = t.synced ? `synced ✓${t.server ? ' via ' + t.server : ''}` : t.synced === false ? 'not synced yet (check network / NTP server)' : 'sync status unknown';
  $('#time-status').textContent = `Box time ${t.now.slice(0, 19).replace('T', ' ')} · ${sync}${t.fake ? ' (dev mode)' : ''}`;
}

// ----------------------------------------------------------------- network
S.net = null;
let netTimer = null;
async function refreshNetwork() {
  const n = await api('GET', '/api/network').catch(() => null);
  if (!n) return;
  S.net = n;
  setPending(n.pending);
  if (S.tab === 'settings') renderNetwork();
}
async function loadNetwork() { await refreshNetwork(); renderNetwork(); }

function setPending(p) {
  clearInterval(netTimer);
  if (!p) { $('#net-pending').classList.add('hidden'); S.netPending = null; return; }
  S.netPending = { ...p, until: Date.now() + p.remaining * 1000 };
  const ip = (p.address || '').split('/')[0];
  const link = $('#net-pending-link');
  link.replaceChildren();
  if (ip && location.hostname !== ip && !location.hostname.endsWith('.local')) {
    link.append('Open ', h('a', { href: `http://${ip}/` }, `http://${ip}/`), ' and press Keep there.');
  }
  const tick = () => {
    const left = Math.max(0, Math.round((S.netPending.until - Date.now()) / 1000));
    $('#net-pending-text').textContent = `New network settings for ${p.iface} (${p.address}). Keep them within ${left}s, or the box goes back to DHCP.`;
    if (left <= 0) {
      clearInterval(netTimer);
      $('#net-pending').classList.add('hidden');
      toast('The static address was not confirmed, so the box went back to DHCP.', true);
      setTimeout(refreshNetwork, 3000);
    }
  };
  $('#net-pending').classList.remove('hidden');
  tick();
  netTimer = setInterval(tick, 1000);
}
$('#net-keep').addEventListener('click', async () => {
  if (await act(() => api('POST', '/api/network/confirm'), 'Network settings kept')) setPending(null);
});
$('#net-undo').addEventListener('click', async () => {
  const p = S.netPending;
  if (!p) return;
  setPending(null);
  act(() => api('POST', '/api/network/ip', { iface: p.iface, method: 'dhcp' }), 'Back to DHCP');
});

const bars = (sig) => ['▂', '▄', '▆', '█'].map((b, i) => (sig >= [1, 35, 60, 80][i] ? b : '·')).join('');
function renderNetwork() {
  const n = S.net;
  if (!n) return;
  $('#net-msg').classList.toggle('hidden', !n.message);
  $('#net-msg').textContent = n.message || '';
  $('#net-form').classList.toggle('hidden', !n.interfaces.length);
  $('#net-ifaces').replaceChildren(...n.interfaces.map((i) => h('div', { class: 'net-if' },
    h('strong', {}, `${i.type === 'wifi' ? 'Wi-Fi' : 'Wired'} (${i.name})`), ' · ',
    i.address ? `${i.address} via ${i.gateway || '—'} · ${i.method === 'static' ? 'static' : 'DHCP'}` : i.state)));
  const sel = $('#net-iface');
  const cur = sel.value;
  sel.replaceChildren(...n.interfaces.filter((i) => i.connection || i.type === 'ethernet')
    .map((i) => h('option', { value: i.name }, `${i.type === 'wifi' ? 'Wi-Fi' : 'Wired'} (${i.name})`)));
  if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
  if (!document.activeElement?.closest('#net-form')) fillNetForm();
  // Wi-Fi
  $('#wifi-box').classList.toggle('hidden', !n.has_wifi);
  const w = n.interfaces.find((i) => i.type === 'wifi');
  $('#wifi-current').textContent = w && w.ssid ? `Connected to “${w.ssid}” ${bars(w.signal || 0)}` : 'Not connected to Wi-Fi.';
}
function fillNetForm() {
  const i = S.net?.interfaces.find((x) => x.name === $('#net-iface').value);
  if (!i) return;
  const method = i.method === 'static' ? 'static' : 'dhcp';
  $$('input[name=net-method]').forEach((r) => { r.checked = r.value === method; });
  $('#net-static').classList.toggle('hidden', method !== 'static');
  const [addr, prefix] = (i.address || '').split('/');
  $('#net-addr').value = addr || '';
  $('#net-prefix').value = prefix || '24';
  $('#net-gw').value = i.gateway || '';
  $('#net-dns').value = (i.dns || []).join(', ');
}
$('#net-iface').addEventListener('change', fillNetForm);
$$('input[name=net-method]').forEach((r) => r.addEventListener('change', () => {
  $('#net-static').classList.toggle('hidden', $('input[name=net-method]:checked').value !== 'static');
}));
$('#net-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const method = $('input[name=net-method]:checked')?.value || 'dhcp';
  const body = { iface: $('#net-iface').value, method };
  if (method === 'static') {
    Object.assign(body, { address: $('#net-addr').value, prefix: $('#net-prefix').value,
      gateway: $('#net-gw').value, dns: $('#net-dns').value });
  }
  const r = await act(() => api('POST', '/api/network/ip', body), method === 'dhcp' ? 'Switching to DHCP…' : null);
  if (r && r.pending) setPending(r.pending);
});

function renderWifiList(nets) {
  $('#wifi-list').replaceChildren(...(nets.length ? nets.map((n) => h('li', {},
    h('span', { class: 'sig', title: `${n.signal}%` }, bars(n.signal)),
    h('span', { class: 'ssid' }, n.ssid, n.security ? ' 🔒' : '', n.in_use ? h('span', { class: 'muted small' }, ' · connected') : ''),
    n.in_use ? '' : h('button', { class: 'btn small', onclick: () => wifiConnect(n.ssid, !!n.security, false) }, 'Connect'),
    n.saved ? h('button', { class: 'btn small ghost', onclick: async () => {
      if (await confirmBox(`Forget “${n.ssid}”?`, 'Forget')) {
        await act(() => api('POST', '/api/network/wifi/forget', { ssid: n.ssid }), 'Network forgotten');
        scanWifi();
      }
    } }, 'Forget') : '')) : [h('li', { class: 'muted' }, 'No networks found.')]));
}
async function scanWifi() {
  $('#wifi-scan').disabled = true;
  $('#wifi-scan').textContent = 'Scanning…';
  const nets = await act(() => api('GET', '/api/network/wifi/scan'));
  $('#wifi-scan').disabled = false;
  $('#wifi-scan').textContent = 'Scan for networks';
  if (nets) renderWifiList(nets);
}
async function wifiConnect(ssid, secured, hidden) {
  let password = '';
  if (secured) {
    const v = await dialog(`Connect to “${ssid}”`, [
      { name: 'password', label: 'Wi-Fi password', type: 'password', required: true },
    ], 'Connect');
    if (!v) return;
    password = v.password;
  }
  toast(`Connecting to “${ssid}”…`);
  const r = await act(() => api('POST', '/api/network/wifi/connect', { ssid, password, hidden }), `Connected to “${ssid}”`);
  if (r) { S.net = r; renderNetwork(); scanWifi(); }
}
$('#wifi-scan').addEventListener('click', scanWifi);
$('#wifi-hidden').addEventListener('click', async () => {
  const v = await dialog('Join a hidden network', [
    { name: 'ssid', label: 'Network name (SSID)', required: true },
    { name: 'password', label: 'Password (leave empty for an open network)', type: 'password' },
  ], 'Connect');
  if (!v) return;
  toast(`Connecting to “${v.ssid}”…`);
  const r = await act(() => api('POST', '/api/network/wifi/connect', { ssid: v.ssid, password: v.password, hidden: true }),
    `Connected to “${v.ssid}”`);
  if (r) { S.net = r; renderNetwork(); }
});

// ------------------------------------------------------------ sound output
async function loadAudio() {
  const a = await act(() => api('GET', '/api/audio'));
  if (!a) return;
  const sel = $('#audio-output');
  const diag = a.diagnostics;
  $('#audio-diag').classList.toggle('hidden', !diag);
  sel.disabled = !!diag && !a.outputs.length;
  $('#audio-test').disabled = !!diag;
  if (diag) {
    $('#audio-diag').replaceChildren(
      h('strong', {}, 'No sound output found.'), ' ',
      h('span', {}, `Sound cards Linux found: ${diag.cards.length ? diag.cards.join('; ') : 'none'}.`),
      h('br'), h('span', { class: 'muted' }, diag.hint));
  }
  sel.replaceChildren(...a.outputs.map((o) => h('option', { value: o.id, disabled: o.connected === false && o.id !== a.selected }, o.label)));
  if (a.selected) sel.value = a.selected;
  $('#audio-cards').textContent = a.cards && a.cards.length && !diag
    ? `Sound cards found: ${a.cards.join('; ')}` : '';
  $('#audio-now').textContent = a.now ? `Now playing through: ${a.now}${a.fake ? ' (dev mode)' : ''}` : (diag ? '' : 'No sound output found');
}
$('#audio-output').addEventListener('change', async (e) => {
  const r = await act(() => api('PUT', '/api/audio', { id: e.target.value }), 'Sound output changed');
  if (r) loadAudio();
});
$('#audio-test').addEventListener('click', () => act(() => api('POST', '/api/audio/test'), 'Test sound played'));

// ----------------------------------------------------------------- storage
const STORAGE_NAMES = { internal: 'Internal storage', usb: 'USB drive', smb: 'Network share', unknown: 'Unknown storage' };
async function loadStorage() {
  const st = await api('GET', '/api/storage');
  S.storage = st;
  renderStorage();
}

function renderStorage() {
  const st = S.storage;
  if (!st) return;
  const what = STORAGE_NAMES[st.type] || st.type;
  const src = st.type === 'usb' ? (st.detail || st.source) : st.type === 'smb' ? st.source : 'on this box';
  $('#storage-status').replaceChildren(
    h('strong', {}, what), ' ', h('span', { class: 'muted' }, src ? `(${src})` : ''), ' · ',
    st.online ? h('span', { class: 'ok' }, 'online') : h('span', { class: 'bad' }, 'offline ⚠'));
  const used = st.total ? 1 - st.free / st.total : 0;
  $('#storage-meter > div').style.width = `${(used * 100).toFixed(1)}%`;
  $('#storage-free').textContent = st.total ? `${gb(st.free)} free of ${gb(st.total)}` : '';
  if (!st.online) {
    $('#storage-free').textContent = st.type === 'smb'
      ? 'The network share cannot be reached. waveDJ keeps trying every minute.'
      : 'The drive is not connected. Plug it back in — waveDJ checks every minute.';
  }
  $('#st-internal').classList.toggle('hidden', st.type === 'internal');
  renderStorageJob(st.job);
}

function renderStorageJob(job) {
  const running = job && !job.done;
  $('#storage-job').classList.toggle('hidden', !running);
  $$('#storage-actions button').forEach((b) => { b.disabled = !!running; });
  if (!running) return;
  $('#storage-step').textContent = `Switching to ${job.target}: ${job.step}…`;
  const bar = $('#storage-progress');
  if (job.progress === null || job.progress === undefined) bar.removeAttribute('value');
  else bar.value = job.progress;
}

function onStorageMessage(job) {
  if (S.storage) S.storage.job = job;
  renderStorageJob(job);
  if (job.done && job.started !== S.lastStorageJobDone) {
    S.lastStorageJobDone = job.started;
    if (job.error) toast(`Storage change failed: ${job.error}`, true);
    else toast(`Now using ${job.target}`);
    invalidateTracks();
    loadPlaylists();
    if (S.tab === 'settings') loadStorage();
    if (S.tab === 'library') loadLibrary();
  }
}

const STOP_HINT = 'Playback stops while the storage is switched.';
const FORMAT_CHOICES = [
  ['exfat', 'exFAT — recommended: works on Windows, Mac and Linux'],
  ['fat32', 'FAT32 — works almost everywhere; files must be under 4 GB'],
  ['ntfs', 'NTFS — Windows; Macs can only read it'],
  ['ext4', 'ext4 — Linux only; Windows cannot open it'],
];
const USABLE_FS = ['exfat', 'vfat', 'ntfs', 'ntfs3', 'ext4', 'ext3', 'ext2', 'btrfs', 'xfs'];
$('#st-usb').addEventListener('click', async () => {
  const drives = await act(() => api('GET', '/api/storage/usb'));
  if (!drives) return;
  if (!drives.length) return toast('No USB drives found. Plug one in, then try again.', true);
  const describe = (d) => {
    const parts = d.partitions.length
      ? d.partitions.map((p) => `${p.fstype || 'empty'} ${p.size}`).join(', ')
      : (d.fstype ? `${d.fstype}` : 'blank');
    const use = d.partitions.find((p) => p.path === d.use_partition);
    const fs = use ? ` · as is: ${use.fstype} ${use.size}` : (d.use_partition ? ` · as is: ${d.fstype}` : ' · needs formatting');
    return `${d.model || 'USB drive'} ${d.size} (${d.path}) — ${parts}${fs}`;
  };
  const byPath = Object.fromEntries(drives.map((d) => [d.path, d]));
  const first = drives[0];
  // A drive whose usable filesystem is much smaller than the drive (e.g. an old installer stick) should be formatted.
  const needsFormat = (d) => {
    if (!d.use_partition) return true;
    const use = d.partitions.find((p) => p.path === d.use_partition);
    return !!use && (use.bytes < 0.5 * d.bytes || !USABLE_FS.includes(use.fstype));
  };
  const v = await dialog('Use a USB drive', [
    { name: 'drive', label: 'Drive', type: 'select', options: drives.map((d) => [d.path, describe(d)]), value: first.path,
      hint: 'Plug the drive in before opening this. ' + STOP_HINT },
    { name: 'format', label: 'Erase and format the whole drive', type: 'checkbox', value: needsFormat(first),
      hint: 'Deletes everything on the drive and uses all of its space. Needed for blank drives and old installer sticks.' },
    { name: 'filesystem', label: 'Format', type: 'select', options: FORMAT_CHOICES, value: 'exfat', show: (x) => x.format },
    { name: 'confirm', label: 'Type ERASE to confirm', required: true, show: (x) => x.format },
    { name: 'copy', label: 'Copy my current library to it', type: 'checkbox', value: true },
  ], 'Switch');
  if (!v) return;
  const d = byPath[v.drive];
  if (v.format && v.confirm.trim() !== 'ERASE') return toast('Type ERASE to confirm formatting', true);
  if (!v.format && !d.use_partition) return toast('That drive has nothing waveDJ can use yet — tick "Erase and format".', true);
  act(() => api('POST', '/api/storage/usb', {
    device: v.format ? d.path : d.use_partition, format: v.format, filesystem: v.filesystem, copy: v.copy,
  }));
});
$('#st-smb').addEventListener('click', async () => {
  const v = await dialog('Use a network share (SMB)', [
    { name: 'share', label: 'Share', placeholder: '//nas.local/music', required: true,
      hint: 'Server name or IP address, then the share name.' },
    { name: 'username', label: 'Username', required: true },
    { name: 'password', label: 'Password', type: 'password' },
    { name: 'copy', label: 'Copy my current library to it', type: 'checkbox', value: true, hint: STOP_HINT },
  ], 'Connect');
  if (!v) return;
  act(() => api('POST', '/api/storage/smb', v));
});
$('#st-internal').addEventListener('click', async () => {
  const v = await dialog('Use internal storage', [
    { name: 'copy', label: 'Copy the library back to internal storage', type: 'checkbox', value: true,
      hint: 'Only works if it fits — the internal storage is small. ' + STOP_HINT },
  ], 'Switch');
  if (!v) return;
  act(() => api('POST', '/api/storage/internal', v));
});

$('#form-playback').addEventListener('submit', (e) => {
  e.preventDefault();
  act(() => api('PUT', '/api/settings', { crossfade: +$('#set-crossfade').value }), 'Saved');
});
$('#form-time').addEventListener('submit', async (e) => {
  e.preventDefault();
  const t = await act(() => api('PUT', '/api/settings/time', { timezone: $('#set-tz').value, ntp_servers: $('#set-ntp').value }), 'Clock settings saved');
  if (t) renderTimeStatus(t);
});
$('#form-password').addEventListener('submit', async (e) => {
  e.preventDefault();
  const r = await act(() => api('POST', '/api/settings/password', { current: $('#pw-current').value, new: $('#pw-new').value }), 'Password changed');
  if (r) $('#pw-current').value = $('#pw-new').value = '';
});

document.addEventListener('keydown', (e) => {
  if (e.target.closest('input, select, textarea, dialog') || S.tab !== 'player') return;
  if (e.code === 'Space') { e.preventDefault(); $('#btn-play').click(); }
});

boot();
