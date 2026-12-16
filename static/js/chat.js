import { api } from './api.js';
import { state } from './state.js';

const SILENT_WAV = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';
const sharedAudio = new Audio();
let activeAudioUrl = null;
let audioUnlocked = false;

export function unlockAudio() {
  if (audioUnlocked) return;
  try {
    sharedAudio.src = SILENT_WAV;
    const p = sharedAudio.play();
    if (p && typeof p.then === 'function') {
      p.then(() => {
        sharedAudio.pause();
        audioUnlocked = true;
      }).catch(() => {});
    }
  } catch {}
}

export function stopAudio() {
  try {
    sharedAudio.pause();
  } catch {}
  if ('speechSynthesis' in window) {
    try {
      window.speechSynthesis.cancel();
    } catch {}
  }
}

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

export function speakReply(text, persona, forcePlay = false) {
  if ((!state.voiceEnabled && !forcePlay) || !text) return;
  try {
    sharedAudio.pause();
  } catch {}
  if (activeAudioUrl) {
    URL.revokeObjectURL(activeAudioUrl);
    activeAudioUrl = null;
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
      if (!state.voiceEnabled && !forcePlay) return;
      activeAudioUrl = URL.createObjectURL(blob);
      sharedAudio.src = activeAudioUrl;
      return sharedAudio.play();
    })
    .catch(() => {
      if ((!state.voiceEnabled && !forcePlay) || !('speechSynthesis' in window)) return;
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(text);
        utter.lang = 'pt-BR';
        utter.rate = persona?.voice_preset?.rate || 1.0;
        utter.pitch = persona?.voice_preset?.pitch || 1.0;
        window.speechSynthesis.speak(utter);
      } catch {}
    });
}

function resolveMessagePersona(personaId) {
  if (personaId && Array.isArray(state.personas)) {
    const found = state.personas.find((p) => p.id === personaId);
    if (found) return found;
  }
  return state.activePersona;
}

// Nomes dos agentes para o selo; carrega uma vez e, se falhar, tenta de novo no próximo loadChat
let agentsPromise = null;
function ensureAgents() {
  if (!agentsPromise) {
    agentsPromise = api
      .getAgents()
      .then((data) => {
        const names = {};
        for (const a of data.agents || []) if (a && a.id) names[a.id] = a.name || a.id;
        state.agentNames = names;
      })
      .catch(() => {
        agentsPromise = null;
      });
  }
  return agentsPromise;
}

function agentBadge(agentId) {
  if (!agentId || agentId === 'geral') return null;
  const name = state.agentNames[agentId];
  if (!name) return null;
  const badge = document.createElement('span');
  badge.className = 'agent-badge';
  badge.textContent = name;
  badge.title = `Respondido pelo agente ${name}`;
  return badge;
}

// Texto com URLs http(s) viram links; só nós de texto e <a> (nunca innerHTML)
const URL_RE = /https?:\/\/[^\s<>"']+/g;

function renderLinkedText(el, text) {
  let last = 0;
  for (const m of text.matchAll(URL_RE)) {
    let url = m[0];
    const trail = url.match(/[.,;:!?)\]]+$/);
    if (trail) url = url.slice(0, -trail[0].length);
    if (!url) continue;
    if (m.index > last) el.appendChild(document.createTextNode(text.slice(last, m.index)));
    const a = document.createElement('a');
    a.href = url;
    a.textContent = url;
    a.target = '_blank';
    a.rel = 'noopener';
    el.appendChild(a);
    last = m.index + url.length;
  }
  if (last < text.length) el.appendChild(document.createTextNode(text.slice(last)));
}

function appendMessage(container, msg, explicitPersona = null) {
  const isUser = msg.role === 'user';
  const row = document.createElement('div');
  row.className = `msg-row ${isUser ? 'user' : 'assistant'}`;
  const msgPersona = explicitPersona || resolveMessagePersona(msg.persona_id);

  if (!isUser) {
    const av = document.createElement('div');
    av.className = 'avatar-circle avatar-sm';
    fillAvatarNode(av, msgPersona);
    row.appendChild(av);
  }

  const el = document.createElement('div');
  el.className = `msg ${isUser ? 'user' : 'assistant'}`;
  if (isUser) el.textContent = msg.content || '';
  else renderLinkedText(el, msg.content || '');
  const badge = isUser ? null : agentBadge(msg.agent_id);
  if (badge) el.prepend(badge);

  if (Array.isArray(msg.actions) && msg.actions.length > 0) {
    const pills = document.createElement('div');
    pills.className = 'action-pills';
    for (const act of msg.actions) {
      const pill = document.createElement('span');
      if (act.requires_confirmation) {
        // O resumo da tool é escrito para o modelo; na tela vale a descrição da ação
        pill.className = 'action-pill pending';
        pill.textContent = `⏳ Aguardando confirmação: ${act.data?.action_label || act.summary || act.tool}`;
      } else {
        pill.className = `action-pill${act.ok ? '' : ' fail'}`;
        pill.textContent = `${act.ok ? '✓' : '!'} ${act.summary || act.tool}`;
      }
      pills.appendChild(pill);
    }
    el.appendChild(pills);
  }

  if (!isUser && msg.content) {
    const footer = document.createElement('div');
    footer.className = 'msg-footer';
    const playBtn = document.createElement('button');
    playBtn.type = 'button';
    playBtn.className = 'play-msg-btn';
    playBtn.textContent = '▶ Ouvir';
    playBtn.onclick = () => {
      unlockAudio();
      speakReply(msg.content, msgPersona, true);
    };
    footer.appendChild(playBtn);
    el.appendChild(footer);
  }

  row.appendChild(el);
  container.appendChild(row);
  container.scrollTop = container.scrollHeight;
}

function removePendingBoxes(container) {
  container.querySelectorAll('.pending-row').forEach((node) => node.remove());
}

// Ação que só roda com o OK do usuário (a IA nunca confirma sozinha)
function appendPendingBox(container, pending, onDataChanged) {
  if (!pending || pending.status !== 'pending') return;
  removePendingBoxes(container);
  const row = document.createElement('div');
  row.className = 'msg-row assistant pending-row';
  const boxEl = document.createElement('div');
  boxEl.className = 'pending-box';
  const text = document.createElement('div');
  text.textContent = `Aguardando sua confirmação: ${pending.summary}`;
  const actions = document.createElement('div');
  actions.className = 'pending-actions';
  const confirmBtn = document.createElement('button');
  confirmBtn.type = 'button';
  confirmBtn.className = 'btn-small btn-primary';
  confirmBtn.textContent = 'Confirmar';
  const cancelBtn = document.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'btn-small btn-secondary';
  cancelBtn.textContent = 'Cancelar';
  actions.append(confirmBtn, cancelBtn);
  boxEl.append(text, actions);
  row.appendChild(boxEl);
  container.appendChild(row);
  container.scrollTop = container.scrollHeight;

  async function resolve(call) {
    confirmBtn.disabled = true;
    cancelBtn.disabled = true;
    try {
      const res = await call(pending.id);
      row.remove();
      appendMessage(container, { role: 'assistant', content: res.reply, actions: res.actions || [] });
      speakReply(res.reply, state.activePersona, false);
      if ((res.actions || []).length && onDataChanged) onDataChanged();
    } catch (err) {
      text.textContent = err.message;
      actions.remove();
    }
  }
  confirmBtn.onclick = () => resolve(api.confirmPending);
  cancelBtn.onclick = () => resolve(api.cancelPending);
}

export async function loadChat(onAuthError, onPersonaSync) {
  const box = document.getElementById('chat-messages');
  const banner = document.getElementById('gemini-banner');
  try {
    const [data] = await Promise.all([api.getChat(), ensureAgents()]);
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
    appendPendingBox(box, data.pending_action, null);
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
  const micBtn = document.getElementById('mic-btn');
  const box = document.getElementById('chat-messages');

  async function sendText(text) {
    const clean = text.trim();
    if (!clean) return;
    unlockAudio();
    // Qualquer mensagem nova resolve ou cancela a pendência no servidor
    removePendingBoxes(box);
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
      const replyPersona = res.persona || state.activePersona;
      appendMessage(
        box,
        { role: 'assistant', content: res.reply, actions: res.actions || [], agent_id: res.agent_id },
        replyPersona
      );
      speakReply(res.reply, replyPersona, false);
      appendPendingBox(box, res.pending_action, onDataChanged);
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

  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (micBtn) {
    if (!SpeechRec) {
      micBtn.classList.add('hidden');
    } else {
      let recognition = null;
      let listening = false;

      const setListening = (on) => {
        listening = on;
        micBtn.classList.toggle('recording', on);
        micBtn.textContent = on ? '⏹' : '🎤';
      };

      micBtn.addEventListener('click', () => {
        unlockAudio();
        if (listening && recognition) {
          recognition.stop();
          return;
        }
        recognition = new SpeechRec();
        recognition.lang = 'pt-BR';
        recognition.interimResults = true;
        recognition.continuous = false;

        recognition.onstart = () => setListening(true);
        recognition.onresult = (event) => {
          let transcript = '';
          let isFinal = false;
          for (let i = event.resultIndex; i < event.results.length; i++) {
            transcript += event.results[i][0].transcript;
            if (event.results[i].isFinal) isFinal = true;
          }
          input.value = transcript.trim();
          if (isFinal && input.value) {
            setListening(false);
            sendText(input.value);
          }
        };
        recognition.onerror = () => setListening(false);
        recognition.onend = () => setListening(false);
        try {
          recognition.start();
        } catch {
          setListening(false);
        }
      });
    }
  }
}
