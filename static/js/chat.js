import { api } from './api.js';
import { state } from './state.js';

export function fillAvatarNode(node, persona) {
  if (!node) return;
  node.innerHTML = '';
  const initials = persona?.fallback_initials || 'AP';
  if (persona?.avatar_url) {
    const img = document.createElement('img');
    img.src = persona.avatar_url;
    img.alt = persona.name || 'Avatar';
    img.onerror = () => {
      node.textContent = initials;
    };
    node.appendChild(img);
  } else {
    node.textContent = initials;
  }
}

let activeAudio = null;

export function speakReply(text, persona) {
  if (!state.voiceEnabled || !text) return;
  if (activeAudio) {
    try {
      activeAudio.pause();
      activeAudio = null;
    } catch {}
  }

  fetch('/api/tts', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, persona_id: persona?.id || null }),
  })
    .then((res) => {
      if (!res.ok) throw new Error('TTS unavailable');
      return res.blob();
    })
    .then((blob) => {
      if (!state.voiceEnabled) return;
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      activeAudio = audio;
      audio.onended = () => URL.revokeObjectURL(url);
      audio.onerror = () => URL.revokeObjectURL(url);
      return audio.play();
    })
    .catch(() => {
      if (!state.voiceEnabled || !('speechSynthesis' in window)) return;
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(text);
        utter.lang = 'pt-BR';
        utter.rate = persona?.voice_preset?.rate || 1.0;
        utter.pitch = persona?.voice_preset?.pitch || 1.0;
        window.speechSynthesis.speak(utter);
      } catch {
        // Ignora caso speechSynthesis não esteja disponível no dispositivo
      }
    });
}

function resolveMessagePersona(personaId) {
  if (personaId && Array.isArray(state.personas)) {
    const found = state.personas.find((p) => p.id === personaId);
    if (found) return found;
  }
  return state.activePersona;
}

function appendMessage(container, msg, explicitPersona = null) {
  const isUser = msg.role === 'user';
  const row = document.createElement('div');
  row.className = `msg-row ${isUser ? 'user' : 'assistant'}`;

  if (!isUser) {
    const av = document.createElement('div');
    av.className = 'avatar-circle avatar-sm';
    fillAvatarNode(av, explicitPersona || resolveMessagePersona(msg.persona_id));
    row.appendChild(av);
  }

  const el = document.createElement('div');
  el.className = `msg ${isUser ? 'user' : 'assistant'}`;
  el.textContent = msg.content || '';

  if (Array.isArray(msg.actions) && msg.actions.length > 0) {
    const pills = document.createElement('div');
    pills.className = 'action-pills';
    for (const act of msg.actions) {
      const pill = document.createElement('span');
      pill.className = `action-pill${act.ok ? '' : ' fail'}`;
      pill.textContent = `${act.ok ? '✓' : '!'} ${act.summary || act.tool}`;
      pills.appendChild(pill);
    }
    el.appendChild(pills);
  }

  row.appendChild(el);
  container.appendChild(row);
  container.scrollTop = container.scrollHeight;
}

export async function loadChat(onAuthError, onPersonaSync) {
  const box = document.getElementById('chat-messages');
  const banner = document.getElementById('gemini-banner');
  try {
    const data = await api.getChat();
    if (Array.isArray(data.personas)) state.personas = data.personas;
    if (data.active_persona && onPersonaSync) {
      onPersonaSync(data.active_persona);
    }
    banner.classList.toggle('hidden', Boolean(data.gemini_configured));
    box.innerHTML = '';
    if (!data.messages.length) {
      appendMessage(box, {
        role: 'assistant',
        content: 'Olá! Posso gerenciar suas compras, tarefas, lembretes, estoque e memória pessoal.',
        actions: [],
      });
    } else {
      for (const m of data.messages) appendMessage(box, m);
    }
  } catch (err) {
    if (err.name === 'AuthRequiredError' || err.message.includes('Autenticação')) {
      onAuthError();
    }
  }
}

export function initChat(onAuthError, onDataChanged, onPersonaSync) {
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const sendBtn = document.getElementById('chat-send-btn');
  const box = document.getElementById('chat-messages');

  async function sendText(text) {
    const clean = text.trim();
    if (!clean) return;
    appendMessage(box, { role: 'user', content: clean, actions: [] });
    input.value = '';
    sendBtn.disabled = true;
    sendBtn.textContent = '...';
    try {
      const res = await api.sendChat(clean);
      document.getElementById('gemini-banner').classList.toggle('hidden', Boolean(res.configured));
      if (res.persona && onPersonaSync) {
        onPersonaSync(res.persona);
      }
      appendMessage(
        box,
        { role: 'assistant', content: res.reply, actions: res.actions || [] },
        res.persona || state.activePersona
      );
      speakReply(res.reply, res.persona || state.activePersona);
      if ((res.actions || []).length > 0 && onDataChanged) {
        onDataChanged();
      }
    } catch (err) {
      if (err.message.includes('Autenticação')) {
        onAuthError();
      } else {
        appendMessage(box, { role: 'assistant', content: `Erro: ${err.message}`, actions: [] });
      }
    } finally {
      sendBtn.disabled = false;
      sendBtn.textContent = 'Enviar';
      input.focus();
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    sendText(input.value);
  });

  document.querySelectorAll('.chip[data-prompt]').forEach((btn) => {
    btn.addEventListener('click', () => sendText(btn.dataset.prompt || ''));
  });
}
