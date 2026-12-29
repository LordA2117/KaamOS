/* KaamOS frontend helpers: auth, API calls, shared UI. */

const TOKEN_KEY = 'kaamos_token';

function refreshIcons(root = document) {
  if (window.lucide && typeof window.lucide.createIcons === 'function') {
    window.lucide.createIcons({
      attrs: {
        'stroke-width': '1.8',
      },
    });
  }
}

function getToken() {
  return localStorage.getItem(TOKEN_KEY) || '';
}

function setToken(token) {
  localStorage.setItem(TOKEN_KEY, token);
}

function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

function decodePayload(token) {
  try {
    const base64 = token.split('.')[1];
    if (!base64) {
      return null;
    }
    const json = decodeURIComponent(
      atob(base64)
        .split('')
        .map((c) => '%' + ('00' + c.charCodeAt(0).toString(16)).slice(-2))
        .join('')
    );
    return JSON.parse(json);
  } catch {
    return null;
  }
}

function currentUser() {
  return decodePayload(getToken());
}

/**
 * Thin wrapper around fetch for the KaamOS JSON API.
 * - Adds the Bearer token when present.
 * - Redirects to /login on 401.
 * - Returns { ok, status, data }.
 */
async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  const token = getToken();
  if (token) {
    headers['Authorization'] = 'Bearer ' + token;
  }

  let body = opts.body;
  if (body instanceof FormData) {
    delete headers['Content-Type'];
  } else if (body && typeof body === 'object') {
    body = JSON.stringify(body);
    headers['Content-Type'] = 'application/json';
  }

  const res = await fetch(path, { ...opts, headers, body });
  if (res.status === 401 && location.pathname !== '/login') {
    clearToken();
    location.href = '/login';
  }

  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('application/json') ? await res.json() : await res.text();
  return { ok: res.ok, status: res.status, data };
}

function showNotice(message, type = 'info') {
  const el = document.createElement('div');
  el.className = `notice notice--${type}`;
  el.textContent = message;
  document.body.insertAdjacentElement('afterbegin', el);
  setTimeout(() => el.remove(), 4000);
}

function formatDateTime(value) {
  if (!value) {
    return '—';
  }
  return new Date(value).toLocaleString();
}

function formatDate(value) {
  if (!value) {
    return '—';
  }
  return new Date(value + 'T00:00:00').toLocaleDateString();
}

function escapeHtml(text) {
  const d = document.createElement('div');
  d.textContent = text == null ? '' : text;
  return d.innerHTML;
}

/* Rebuild the navigation based on the signed-in user's role. */
async function renderNav() {
  let user = currentUser();
  if (getToken() && (!user || !user.role)) {
    const res = await api('/api/auth/me');
    user = res.ok ? res.data : null;
  }

  // Desktop (inline) elements
  const inlineUser = document.getElementById('navbarUser');
  const inlineUserName = document.getElementById('navbarUserName');
  const inlineLogin = document.getElementById('loginLink');
  const inlineRegister = document.getElementById('registerLink');
  const inlineLogout = document.getElementById('logoutBtn');

  // Mobile drawer elements
  const mobileUser = document.getElementById('mobileUser');
  const mobileUserName = document.getElementById('mobileUserName');
  const mobileLogin = document.getElementById('mobileLoginLink');
  const mobileRegister = document.getElementById('mobileRegisterLink');
  const mobileLogout = document.getElementById('mobileLogoutBtn');

  const setVisible = (el, show) => {
    if (el) {
      el.style.display = show ? '' : 'none';
    }
  };

  const userLabel =
    user
      ? (user.name || user.email) + ' · ' + String(user.role || '').replace(/^\w/, (c) => c.toUpperCase())
      : '';

  if (user) {
    setVisible(inlineUser, true);
    setVisible(inlineLogin, false);
    setVisible(inlineRegister, false);
    setVisible(inlineLogout, true);
    setVisible(mobileUser, true);
    setVisible(mobileLogin, false);
    setVisible(mobileRegister, false);
    setVisible(mobileLogout, true);
    if (inlineUserName) inlineUserName.textContent = userLabel;
    if (mobileUserName) mobileUserName.textContent = userLabel;

    const role = String(user.role || '').toLowerCase();
    const allowed = (el) => {
      const raw = el.dataset.roles;
      if (!raw) return true;
      const roles = raw.split(/\s+/);
      return roles.includes('*') || roles.includes(role);
    };
    document.querySelectorAll('[data-roles]').forEach((link) => {
      link.style.display = allowed(link) ? '' : 'none';
    });
  } else {
    setVisible(inlineUser, false);
    setVisible(inlineLogin, true);
    setVisible(inlineRegister, true);
    setVisible(inlineLogout, false);
    setVisible(mobileUser, false);
    setVisible(mobileLogin, true);
    setVisible(mobileRegister, true);
    setVisible(mobileLogout, false);
    if (inlineUserName) inlineUserName.textContent = '';
    if (mobileUserName) mobileUserName.textContent = '';

    document.querySelectorAll('[data-roles]').forEach((link) => {
      const raw = link.dataset.roles;
      link.style.display = raw && raw.split(/\s+/).includes('*') ? '' : 'none';
    });
  }
}

async function doLogout() {
  try {
    await api('/api/auth/logout', { method: 'POST' });
  } catch {
    // Ignore errors; clear token regardless.
  }
  clearToken();
  location.href = '/login';
}

document.addEventListener('DOMContentLoaded', () => {
  refreshIcons();
  const iconObserver = new MutationObserver(() => {
    window.requestAnimationFrame(() => refreshIcons());
  });
  iconObserver.observe(document.body, {
    childList: true,
    subtree: true,
  });
  renderNav();

  const btn = document.getElementById('mobileMenuBtn');
  const menu = document.getElementById('mobileMenu');
  if (btn && menu) {
    btn.addEventListener('click', function () {
      menu.classList.toggle('hidden');
    });
  }

  const inlineLogout = document.getElementById('logoutBtn');
  const mobileLogout = document.getElementById('mobileLogoutBtn');
  if (inlineLogout) {
    inlineLogout.addEventListener('click', doLogout);
  }
  if (mobileLogout) {
    mobileLogout.addEventListener('click', doLogout);
  }
});

/* ------------------------------------------------------------------ */
/* Voice recording helpers                                            */
/* ------------------------------------------------------------------ */

let mediaRecorder = null;
let audioChunks = [];
let recordingStart = 0;

/**
 * Check whether the browser supports audio recording.
 */
function voiceRecordingSupported() {
  return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
}

/**
 * Start recording audio from the microphone. Resolves when recording starts.
 */
async function startRecording() {
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    throw new Error('Already recording.');
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  mediaRecorder = new MediaRecorder(stream);
  audioChunks = [];
  mediaRecorder.ondataavailable = (e) => {
    if (e.data.size > 0) {
      audioChunks.push(e.data);
    }
  };
  mediaRecorder.start(200); // collect data every 200ms
  recordingStart = Date.now();
  return stream;
}

/**
 * Stop recording and return a Promise that resolves with a Blob (webm).
 */
function stopRecording() {
  return new Promise((resolve, reject) => {
    if (!mediaRecorder) {
      return reject(new Error('No recorder started.'));
    }
    mediaRecorder.onstop = () => {
      const stream = mediaRecorder.stream;
      stream.getTracks().forEach((t) => t.stop());
      mediaRecorder = null;
      const blob = new Blob(audioChunks, { type: 'audio/webm' });
      audioChunks = [];
      resolve(blob);
    };
    mediaRecorder.onerror = (e) => reject(e.error);
    mediaRecorder.stop();
  });
}

/**
 * Is the recorder currently active?
 */
function isRecording() {
  return !!mediaRecorder && mediaRecorder.state === 'recording';
}

/**
 * Upload a recorded audio blob to the server. Returns the file_id.
 */
async function uploadAudio(blob) {
  const fd = new FormData();
  fd.append('audio', blob, 'recording.webm');
  const res = await api('/api/voice/upload', { method: 'POST', body: fd });
  if (!res.ok) {
    throw new Error(res.data.error || 'Upload failed.');
  }
  return res.data.file_id;
}

/**
 * Send a file_id (or raw blob) to /api/voice/converse for transcription +
 * processing + TTS. Returns the JSON response.
 */
async function converseVoice(fileId, mode = 'reply') {
  const res = await api('/api/voice/converse', {
    method: 'POST',
    body: { file_id: fileId, mode },
  });
  if (!res.ok) {
    throw new Error(res.data.error || 'Voice processing failed.');
  }
  return res.data;
}

/**
 * Play base64-encoded audio in an <audio> element.
 */
function playBase64Audio(base64, containerId) {
  const container = document.getElementById(containerId);
  if (!container) {
    return;
  }
  container.innerHTML = `
    <audio controls autoplay src="data:audio/wav;base64,${base64}"></audio>
  `;
}
