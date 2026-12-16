import { startAlerts } from './alerts.js';
import { api } from './api.js';
import { fillAvatarNode, initChat, loadChat, stopAudio, unlockAudio } from './chat.js';
import { state } from './state.js';
import { renderTab } from './tabs.js';

const pinOverlay = document.getElementById('pin-overlay');
const pinForm = document.getElementById('pin-form');
const pinInput = document.getElementById('pin-input');
const pinError = document.getElementById('pin-error');
const subtitle = document.getElementById('status-subtitle');
const headerAvatar = document.getElementById('header-avatar');
const personaTitle = document.getElementById('active-persona-title');
const personaSwitcher = document.getElementById('persona-switcher');
const voiceToggleBtn = document.getElementById('voice-toggle-btn');

function showPinLock() {
  pinOverlay.classList.remove('hidden');
  pinInput.focus();
}

function hidePinLock() {
  pinOverlay.classList.add('hidden');
  pinError.classList.add('hidden');
  pinInput.value = '';
}

function applyActivePersona(persona) {
  if (!persona) return;
  state.activePersona = persona;
  if (personaTitle) personaTitle.textContent = persona.name;
  fillAvatarNode(headerAvatar, persona);
  renderPersonaSwitcher();
}

async function selectPersonaById(personaId) {
  try {
    const res = await api.setActivePersona(personaId);
    if (Array.isArray(res.personas)) state.personas = res.personas;
    applyActivePersona(res.active_persona);
  } catch (err) {
    if (err.message.includes('Autenticação')) showPinLock();
  }
}

function renderPersonaSwitcher() {
  if (!personaSwitcher || !Array.isArray(state.personas)) return;
  personaSwitcher.innerHTML = '';
  // Com uma persona só não há o que alternar
  personaSwitcher.classList.toggle('hidden', state.personas.length < 2);
  if (headerAvatar) {
    const canCycle = state.personas.length > 1;
    headerAvatar.style.cursor = canCycle ? 'pointer' : '';
    headerAvatar.title = canCycle ? 'Toque para alternar a persona' : '';
  }
  for (const p of state.personas) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `persona-pill${state.activePersona?.id === p.id ? ' active' : ''}`;
    btn.textContent = p.label || p.name;
    btn.title = `Alternar para ${p.name}`;
    btn.onclick = () => selectPersonaById(p.id);
    personaSwitcher.appendChild(btn);
  }
}

function nextPersonaId() {
  const list = state.personas;
  if (!Array.isArray(list) || list.length < 2) return null;
  const idx = list.findIndex((p) => p.id === state.activePersona?.id);
  return list[(idx + 1) % list.length].id;
}

function syncVoiceIcon() {
  if (!voiceToggleBtn) return;
  voiceToggleBtn.textContent = state.voiceEnabled ? '🔊' : '🔇';
  voiceToggleBtn.title = state.voiceEnabled ? 'Voz ligada' : 'Voz desligada';
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll('.nav-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.tab === tabName);
  });
  document.querySelectorAll('.tab-view').forEach((sec) => {
    sec.classList.toggle('active', sec.id === `view-${tabName}`);
  });
  if (tabName === 'chat') {
    loadChat(showPinLock, applyActivePersona);
  } else {
    renderTab(tabName, showPinLock);
  }
}

async function bootstrap() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  document.querySelectorAll('.nav-btn').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  document.getElementById('refresh-btn').addEventListener('click', () => {
    switchTab(state.activeTab);
  });

  document.getElementById('diag-btn').addEventListener('click', () => {
    switchTab('diagnostics');
  });

  if (headerAvatar) {
    // Avatar do topo alterna para a próxima persona da lista (volta à primeira no fim)
    headerAvatar.addEventListener('click', () => {
      const nextId = nextPersonaId();
      if (nextId) selectPersonaById(nextId);
    });
  }

  syncVoiceIcon();
  if (voiceToggleBtn) {
    voiceToggleBtn.addEventListener('click', () => {
      state.voiceEnabled = !state.voiceEnabled;
      try {
        localStorage.setItem('assistant_voice_enabled', String(state.voiceEnabled));
      } catch {}
      syncVoiceIcon();
      if (state.voiceEnabled) {
        unlockAudio();
      } else {
        stopAudio();
      }
    });
  }

  initChat(
    showPinLock,
    () => {
      if (state.activeTab !== 'chat') renderTab(state.activeTab, showPinLock);
    },
    applyActivePersona
  );

  pinForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    pinError.classList.add('hidden');
    try {
      await api.login(pinInput.value);
      hidePinLock();
      await loadInitialData();
    } catch (err) {
      pinError.textContent = err.message || 'PIN inválido';
      pinError.classList.remove('hidden');
    }
  });

  await loadInitialData();
}

async function loadInitialData() {
  const status = await api.authStatus();
  state.geminiConfigured = status.gemini_configured;
  subtitle.textContent = status.gemini_configured
    ? 'Gemini conectado · America/Sao_Paulo'
    : 'Modo local · America/Sao_Paulo';

  if (status.auth_required && !status.authenticated) {
    showPinLock();
    return;
  }
  hidePinLock();
  await loadChat(showPinLock, applyActivePersona);
  startAlerts(showPinLock, () => {
    if (state.activeTab !== 'chat') renderTab(state.activeTab, showPinLock);
  });
}

bootstrap();
