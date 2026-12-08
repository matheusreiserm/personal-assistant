import { api } from './api.js';
import { speakReply } from './chat.js';
import { state } from './state.js';

const POLL_MS = 30000;
// Saúde não é falada: só aparece na faixa e no Diagnóstico
const SPOKEN_RULES = new Set(['reminder_due', 'tasks_overdue', 'daily_digest']);
const SNOOZE_OPTIONS = [
  ['10min', '10 min'],
  ['1h', '1 h'],
  ['amanha_9h', 'Amanhã 9h'],
];
const ANNOUNCED_KEY = 'assistant_alerts_announced';

const banner = document.getElementById('alert-banner');
const badge = document.getElementById('today-badge');
let pollTimer = null;
let busy = false;
let onAuthError = () => {};
let onDataChanged = () => {};

function loadAnnounced() {
  try {
    return new Set(JSON.parse(localStorage.getItem(ANNOUNCED_KEY) || '[]'));
  } catch {
    return new Set();
  }
}

// Alertas já falados, para não repetir entre consultas nem ao recarregar a página
const announced = loadAnnounced();

function saveAnnounced() {
  try {
    localStorage.setItem(ANNOUNCED_KEY, JSON.stringify([...announced].slice(-200)));
  } catch {}
}

function button(label, className, onClick) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = className;
  btn.textContent = label;
  btn.addEventListener('click', onClick);
  return btn;
}

async function act(call) {
  if (busy) return;
  busy = true;
  try {
    await call();
    onDataChanged();
  } catch (err) {
    if (err.message.includes('Autenticação')) onAuthError();
  } finally {
    busy = false;
    refreshAlerts();
  }
}

function renderBanner(alerts) {
  banner.innerHTML = '';
  if (!alerts.length) {
    banner.classList.add('hidden');
    return;
  }
  const alert = alerts[0];
  const text = document.createElement('div');
  text.className = 'alert-text';
  const title = document.createElement('strong');
  title.textContent = `🔔 ${alert.title}`;
  text.append(title, document.createTextNode(`\n${alert.message}`));
  if (alerts.length > 1) {
    const more = document.createElement('div');
    more.className = 'alert-more';
    more.textContent = `+${alerts.length - 1} alerta(s) na fila`;
    text.appendChild(more);
  }

  const actions = document.createElement('div');
  actions.className = 'alert-actions';
  if (alert.rule === 'reminder_due') {
    for (const [preset, label] of SNOOZE_OPTIONS) {
      actions.appendChild(
        button(label, 'btn-small btn-secondary', () => act(() => api.snoozeAlert(alert.id, preset)))
      );
    }
    actions.appendChild(
      button('✓ Feito', 'btn-small btn-primary', () => act(() => api.ackAlert(alert.id)))
    );
  } else {
    actions.appendChild(button('OK', 'btn-small btn-primary', () => act(() => api.ackAlert(alert.id))));
  }
  banner.append(text, actions);
  banner.classList.remove('hidden');
}

function renderBadge(count) {
  if (!badge) return;
  badge.textContent = count > 9 ? '9+' : String(count);
  badge.classList.toggle('hidden', count === 0);
}

function announce(alerts) {
  const fresh = alerts.filter((a) => !announced.has(a.id));
  if (!fresh.length) return;
  for (const a of fresh) announced.add(a.id);
  saveAnnounced();
  const spoken = fresh.filter((a) => SPOKEN_RULES.has(a.rule));
  if (state.voiceEnabled && spoken.length) {
    speakReply(spoken.map((a) => `${a.title}. ${a.message}`).join(' '), state.activePersona);
  }
}

export async function refreshAlerts() {
  try {
    const data = await api.getAlerts();
    const alerts = data.alerts || [];
    renderBanner(alerts);
    renderBadge(alerts.length);
    announce(alerts);
  } catch (err) {
    if (err.message.includes('Autenticação')) onAuthError();
  }
}

export function startAlerts(authErrorCb, dataChangedCb) {
  onAuthError = authErrorCb;
  onDataChanged = dataChangedCb;
  refreshAlerts();
  if (pollTimer) return;
  pollTimer = setInterval(() => {
    if (document.visibilityState === 'visible') refreshAlerts();
  }, POLL_MS);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') refreshAlerts();
  });
}
