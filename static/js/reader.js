import { api, AuthRequiredError } from './api.js';

const form = document.querySelector('#reader-form');
const status = document.querySelector('#reader-status');
const player = document.querySelector('#reader-player');
const download = document.querySelector('#reader-download');
const voiceSelect = form.querySelector('select[name="voice"]');
const submitButton = form.querySelector('button');
const NO_VOICES = 'Nenhuma voz do Leitor configurada (veja config/personas.toml).';
const LOAD_ERROR = 'Não foi possível carregar as vozes do Leitor.';
let busy = false;
let hasVoices = false;

function syncButton() {
  submitButton.disabled = busy || !hasVoices;
}

// Vozes = personas com bloco [persona.reader]; valor enviado = id da persona
async function loadVoices() {
  let data;
  try {
    data = await api.getPersonas();
  } catch (err) {
    if (!(err instanceof AuthRequiredError) && !hasVoices) status.textContent = LOAD_ERROR;
    return;
  }
  const voices = (data.personas || []).filter((p) => p.reader_label);
  const previous = voiceSelect.value;
  voiceSelect.innerHTML = '';
  for (const p of voices) {
    const option = document.createElement('option');
    option.value = p.id;
    option.textContent = p.reader_label;
    voiceSelect.appendChild(option);
  }
  const ids = voices.map((p) => p.id);
  const activeId = data.active_persona?.id;
  if (ids.includes(previous)) voiceSelect.value = previous;
  else if (ids.includes(activeId)) voiceSelect.value = activeId;
  hasVoices = voices.length > 0;
  voiceSelect.disabled = !hasVoices;
  if (!hasVoices) status.textContent = NO_VOICES;
  else if ([NO_VOICES, LOAD_ERROR].includes(status.textContent)) status.textContent = '';
  syncButton();
}

document.querySelector('.nav-btn[data-tab="reader"]')?.addEventListener('click', loadVoices);
syncButton();
loadVoices();

function* passages(text) {
  for (let paragraph of text.trim().split(/\n\s*\n/u)) {
    paragraph = paragraph.trim();
    while (paragraph.length > 480) {
      const head = paragraph.slice(0, 480);
      const space = head.search(/\s+\S*$/u);
      let cut = space > 0 ? space : 480;
      if (/[\uD800-\uDBFF]/.test(paragraph[cut - 1])) cut--;
      yield paragraph.slice(0, cut);
      paragraph = paragraph.slice(cut).trimStart();
    }
    if (paragraph) yield paragraph;
  }
}

function wavHeader(size) {
  const buffer = new ArrayBuffer(44);
  const view = new DataView(buffer);
  const label = (offset, text) => new Uint8Array(buffer, offset, text.length).set(new TextEncoder().encode(text));
  label(0, 'RIFF');
  view.setUint32(4, size + 36, true);
  label(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 24000, true);
  view.setUint32(28, 48000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  label(36, 'data');
  view.setUint32(40, size, true);
  return buffer;
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(form));
  const chunks = [...passages(values.text)];
  if (busy) return;
  if (!hasVoices || !values.voice) { status.textContent = NO_VOICES; return; }
  if (!chunks.length) { status.textContent = 'Digite o texto para leitura.'; return; }
  busy = true;
  syncButton();
  let part = 0;
  try {
    const audio = [];
    for (const text of chunks) {
      part++;
      status.textContent = `Gerando trecho ${part} de ${chunks.length}…`;
      const response = await fetch('/api/reader/speech', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({...values, text, speed: Number(values.speed)})
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(typeof error.detail === 'string' ? error.detail : 'Falha ao gerar o áudio.');
      }
      audio.push(await response.blob());
    }
    const wav = values.format === 'wav';
    if (wav) audio.unshift(wavHeader(audio.reduce((size, blob) => size + blob.size, 0)));
    const url = URL.createObjectURL(new Blob(audio, {type: wav ? 'audio/wav' : 'audio/mpeg'}));
    if (player.src) URL.revokeObjectURL(player.src);
    player.src = download.href = url;
    download.download = `leitura-${values.voice}.${values.format}`;
    download.textContent = 'Baixar ' + values.format.toUpperCase();
    player.hidden = download.hidden = false;
    status.textContent = 'Áudio pronto.';
  } catch (error) {
    status.textContent = `Trecho ${part}: ${error.message}`;
  } finally {
    busy = false;
    syncButton();
  }
});
