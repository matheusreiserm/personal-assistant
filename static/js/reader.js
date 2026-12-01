const form = document.querySelector('#reader-form');
const status = document.querySelector('#reader-status');
const player = document.querySelector('#reader-player');
const download = document.querySelector('#reader-download');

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
  const button = form.querySelector('button');
  if (button.disabled) return;
  if (!chunks.length) { status.textContent = 'Digite o texto para leitura.'; return; }
  button.disabled = true;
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
    button.disabled = false;
  }
});
