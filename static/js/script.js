/* KaamOS frontend helpers: auth, API calls, shared UI. */

const TOKEN_KEY = 'kaamos_token';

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
function renderNav() {
  const user = currentUser();
  const loginLink = document.getElementById('loginLink');
  const registerLink = document.getElementById('registerLink');
  const logoutBtn = document.getElementById('logoutBtn');
  const userText = document.getElementById('navbarUser');
  const menu = document.getElementById('navbarMenu');

  if (user) {
    const role = String(user.role || '').toLowerCase();
    const allowed = (el) => {
      const raw = el.dataset.roles;
      if (!raw) {
        return true; // visible to everyone
      }
      const roles = raw.split(/\s+/);
      return roles.includes('*') || roles.includes(role);
    };

    loginLink.style.display = 'none';
    registerLink.style.display = 'none';
    logoutBtn.style.display = '';
    userText.textContent =
      (user.name || user.email) + ' · ' + String(user.role || '').replace(/^\w/, (c) => c.toUpperCase());

    if (menu) {
      [...menu.children].forEach((link) => {
        link.style.display = allowed(link) ? '' : 'none';
      });
    }
  } else {
    loginLink.style.display = '';
    registerLink.style.display = '';
    logoutBtn.style.display = 'none';
    userText.textContent = '';
    if (menu) {
      [...menu.children].forEach((link) => {
        const raw = link.dataset.roles;
        link.style.display = raw && raw.split(/\s+/).includes('*') ? '' : 'none';
      });
    }
  }
}

document.addEventListener('DOMContentLoaded', () => {
  renderNav();
  const toggle = document.querySelector('.navbar__toggle');
  const menu = document.getElementById('navbarMenu');
  if (toggle && menu) {
    toggle.addEventListener('click', () => menu.classList.toggle('open'));
  }
  const logoutBtn = document.getElementById('logoutBtn');
  if (logoutBtn) {
    logoutBtn.addEventListener('click', () => {
      clearToken();
      location.href = '/login';
    });
  }
});
