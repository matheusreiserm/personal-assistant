import { api } from './api.js';
import { fillAvatarNode, initChat, loadChat } from './chat.js';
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

function renderPersonaSwitcher() {
  if (!personaSwitcher || !Array.isArray(state.personas)) return;
  personaSwitcher.innerHTML = '';
  for (const p of state.personas) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `persona-pill${state.activePersona?.id === p.id ? ' active' : ''}`;
    btn.textContent = p.id === 'lule' ? 'Painho' : p.name;
    btn.title = `Alternar para ${p.name}`;
    btn.onclick = async () => {
      try {
        const res = await api.setActivePersona(p.id);
        if (Array.isArray(res.personas)) state.personas = res.personas;
        applyActivePersona(res.active_persona);
      } catch (err) {
        if (err.message.includes('Autenticação')) showPinLock();
      }
    };
    personaSwitcher.appendChild(btn);
  }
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

  if (voiceToggleBtn) {
    voiceToggleBtn.addEventListener('click', () => {
      state.voiceEnabled = !state.voiceEnabled;
      voiceToggleBtn.textContent = state.voiceEnabled ? '🔊' : '🔇';
      if (!state.voiceEnabled && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel();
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
}

bootstrap();
