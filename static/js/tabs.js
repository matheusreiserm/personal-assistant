import { api } from './api.js';
import { state } from './state.js';

function el(tag, className, text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

export async function renderShopping(onAuthError) {
  const view = document.getElementById('view-shopping');
  view.innerHTML = '';

  const card = el('div', 'card');
  const title = el('h2', 'section-title', 'Lista de Compras');
  card.appendChild(title);

  const form = el('form', 'inline-form');
  const nameIn = el('input');
  nameIn.placeholder = 'Ex.: Café, leite...';
  nameIn.required = true;
  const qtyIn = el('input');
  qtyIn.placeholder = 'Qtd (ex: 1)';
  qtyIn.value = '1';
  qtyIn.style.maxWidth = '100px';
  const addBtn = el('button', 'btn-primary', 'Adicionar');
  addBtn.type = 'submit';
  form.append(nameIn, qtyIn, addBtn);
  card.appendChild(form);

  const listBox = el('div', 'list-stack');
  card.appendChild(listBox);

  const clearBtn = el('button', 'btn-secondary', 'Limpar itens comprados');
  clearBtn.type = 'button';
  card.appendChild(clearBtn);
  view.appendChild(card);

  async function refresh() {
    try {
      const data = await api.getShopping();
      listBox.innerHTML = '';
      if (!data.items.length) {
        listBox.appendChild(el('div', 'empty-state', 'Nenhum item na lista de compras.'));
        return;
      }
      for (const item of data.items) {
        const row = el('div', 'row-item');
        const main = el('div', 'row-main');
        const t = el('div', `row-title${item.checked ? ' done' : ''}`, item.name);
        const m = el('div', 'row-meta', `Qtd: ${item.quantity}`);
        main.append(t, m);

        const actions = el('div', 'row-actions');
        const toggleBtn = el('button', 'btn-small btn-secondary', item.checked ? 'Desmarcar' : '✓ Comprado');
        toggleBtn.onclick = async () => {
          await api.patchShopping(item.id, { checked: !item.checked });
          refresh();
        };
        const delBtn = el('button', 'btn-small btn-danger', '✕');
        delBtn.onclick = async () => {
          await api.deleteShopping(item.id);
          refresh();
        };
        actions.append(toggleBtn, delBtn);
        row.append(main, actions);
        listBox.appendChild(row);
      }
    } catch (err) {
      if (err.message.includes('Autenticação')) onAuthError();
    }
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!nameIn.value.trim()) return;
    await api.addShopping(nameIn.value.trim(), qtyIn.value.trim() || '1');
    nameIn.value = '';
    refresh();
  });

  clearBtn.addEventListener('click', async () => {
    await api.clearShoppingChecked();
    refresh();
  });

  await refresh();
}

// --- Registro rápido (hábitos, foco, métricas e notas) ---
const FOCUS_KEY = 'assistant_focus_timer';
const FOCUS_NAME_KEY = 'assistant_focus_last_name';
const FOCUS_MAX_MIN = 720;
let focusTick = null;
let todayRenderSeq = 0;

export function stopFocusTick() {
  if (focusTick) {
    clearInterval(focusTick);
    focusTick = null;
  }
}

function readFocusTimer() {
  try {
    const t = JSON.parse(localStorage.getItem(FOCUS_KEY) || 'null');
    if (t && typeof t.name === 'string' && Number.isFinite(t.startedAt)) return t;
  } catch {}
  return null;
}

function writeFocusTimer(timer) {
  try {
    if (timer) localStorage.setItem(FOCUS_KEY, JSON.stringify(timer));
    else localStorage.removeItem(FOCUS_KEY);
  } catch {}
}

function readStr(key) {
  try {
    return localStorage.getItem(key) || '';
  } catch {
    return '';
  }
}

function writeStr(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {}
}

function fmtElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = String(Math.floor((total % 3600) / 60)).padStart(2, '0');
  const s = String(total % 60).padStart(2, '0');
  return h ? `${h}:${m}:${s}` : `${m}:${s}`;
}

function fmtClock(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(11, 16);
  return d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
}

function fmtNumber(value) {
  if (value === null || value === undefined || value === '') return '?';
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString('pt-BR', { maximumFractionDigits: 2 }) : String(value);
}

function entryTitle(e) {
  const unit = e.unit ? ` ${e.unit}` : '';
  if (e.kind === 'focus') return `⏱ ${e.name} · ${fmtNumber(e.value)} min`;
  if (e.kind === 'habit') return `✓ ${e.name}`;
  if (e.kind === 'metric') return `📏 ${e.name}: ${fmtNumber(e.value)}${unit}`;
  if (e.kind === 'note') return `📝 ${e.note || e.name}`;
  return `${e.name}`;
}

function lifeCard(onAuthError) {
  const card = el('div', 'card life-card');
  card.appendChild(el('h2', 'section-title', 'Registro rápido'));
  const msg = el('div', 'life-msg hidden');
  msg.setAttribute('role', 'status');
  card.appendChild(msg);
  let busy = false;

  function say(text, kind = 'error') {
    msg.textContent = text;
    msg.className = `life-msg ${kind}`;
  }
  function clearMsg() {
    msg.className = 'life-msg hidden';
    msg.textContent = '';
  }
  function friendly(err) {
    const text = err?.message || '';
    // 404 genérico do FastAPI: servidor sem a API de registros
    if (text === 'Not Found') return 'o servidor ainda não oferece registros (404).';
    return text || 'erro desconhecido';
  }
  function handleError(err) {
    if (err.message.includes('Autenticação')) onAuthError();
    else say(`Falha ao registrar: ${friendly(err)}`);
  }

  // Envia um registro; devolve true se gravou
  async function save(entry, okText) {
    if (busy) return false;
    busy = true;
    card.classList.add('busy');
    try {
      await api.addLifelog(entry);
      say(okText, 'ok');
      refresh();
      return true;
    } catch (err) {
      handleError(err);
      return false;
    } finally {
      busy = false;
      card.classList.remove('busy');
    }
  }

  // Cronômetro de foco
  const focusBox = el('div', 'life-section');
  card.appendChild(focusBox);

  function renderFocus() {
    stopFocusTick();
    focusBox.innerHTML = '';
    focusBox.appendChild(el('div', 'life-label', 'Foco'));
    const timer = readFocusTimer();
    if (!timer) {
      const form = el('form', 'inline-form');
      const nameIn = el('input');
      nameIn.placeholder = 'Em que você vai focar?';
      nameIn.value = readStr(FOCUS_NAME_KEY);
      nameIn.maxLength = 120;
      const startBtn = el('button', 'btn-primary', '▶ Iniciar foco');
      startBtn.type = 'submit';
      form.append(nameIn, startBtn);
      form.addEventListener('submit', (e) => {
        e.preventDefault();
        const name = nameIn.value.trim();
        if (!name) {
          say('Diga em que você vai focar.');
          nameIn.focus();
          return;
        }
        writeStr(FOCUS_NAME_KEY, name);
        writeFocusTimer({ name, startedAt: Date.now() });
        clearMsg();
        renderFocus();
      });
      focusBox.appendChild(form);
      return;
    }

    const box = el('div', 'focus-timer');
    const info = el('div', 'focus-info');
    info.append(
      el('div', 'row-title', timer.name),
      el('div', 'row-meta', `Desde ${fmtClock(new Date(timer.startedAt).toISOString())}`)
    );
    const clock = el('div', 'focus-clock', fmtElapsed(Date.now() - timer.startedAt));
    const acts = el('div', 'row-actions');
    const doneBtn = el('button', 'btn-small btn-primary', '■ Concluir');
    doneBtn.type = 'button';
    const cancelBtn = el('button', 'btn-small btn-secondary', 'Cancelar');
    cancelBtn.type = 'button';
    acts.append(doneBtn, cancelBtn);
    box.append(info, clock, acts);
    focusBox.appendChild(box);

    focusTick = setInterval(() => {
      // Sai sozinho se a aba mudou ou o card foi redesenhado
      if (!clock.isConnected || state.activeTab !== 'today') {
        stopFocusTick();
        return;
      }
      clock.textContent = fmtElapsed(Date.now() - timer.startedAt);
    }, 1000);

    doneBtn.onclick = async () => {
      const elapsed = Date.now() - timer.startedAt;
      if (elapsed < 60000) {
        writeFocusTimer(null);
        renderFocus();
        say('Foco muito curto (menos de 1 min): não registrado.', 'warn');
        return;
      }
      let minutes = Math.max(1, Math.round(elapsed / 60000));
      let note = '';
      if (minutes > FOCUS_MAX_MIN) {
        minutes = FOCUS_MAX_MIN;
        note = ` (limite de ${FOCUS_MAX_MIN} min)`;
      }
      doneBtn.disabled = true;
      const ok = await save(
        {
          kind: 'focus',
          name: timer.name,
          value: minutes,
          unit: 'min',
          occurred_at: new Date(timer.startedAt).toISOString(),
        },
        `Foco registrado: ${timer.name}, ${minutes} min${note}.`
      );
      if (ok) {
        writeFocusTimer(null);
        renderFocus();
      } else {
        doneBtn.disabled = false;
      }
    };
    cancelBtn.onclick = () => {
      writeFocusTimer(null);
      renderFocus();
      say('Sessão de foco descartada.', 'warn');
    };
  }

  // Hábito
  const habitBox = el('div', 'life-section');
  habitBox.appendChild(el('div', 'life-label', 'Hábito'));
  const hForm = el('form', 'inline-form');
  const hName = el('input');
  hName.placeholder = 'Hábito (ex.: beber água)';
  hName.maxLength = 120;
  const hBtn = el('button', 'btn-primary', '✓ Feito');
  hBtn.type = 'submit';
  hForm.append(hName, hBtn);
  const chips = el('div', 'life-chips');
  habitBox.append(hForm, chips);
  card.appendChild(habitBox);

  hForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = hName.value.trim();
    if (!name) {
      say('Escreva o nome do hábito.');
      return;
    }
    if (await save({ kind: 'habit', name }, `Hábito registrado: ${name}.`)) hName.value = '';
  });

  // Outro registro: métrica ou nota
  const otherBox = el('div', 'life-section');
  otherBox.appendChild(el('div', 'life-label', 'Outro registro'));
  const oForm = el('form', 'inline-form');
  const kindSel = el('select');
  kindSel.setAttribute('aria-label', 'Tipo de registro');
  for (const [v, label] of [
    ['metric', 'Métrica'],
    ['note', 'Nota'],
  ]) {
    const opt = el('option', '', label);
    opt.value = v;
    kindSel.appendChild(opt);
  }
  const oName = el('input');
  oName.maxLength = 120;
  oName.setAttribute('aria-label', 'Nome do registro');
  const oValue = el('input', 'life-num');
  // Texto com teclado decimal: aceita vírgula (type=number recusa "71,5" em alguns navegadores)
  oValue.inputMode = 'decimal';
  oValue.placeholder = 'Valor';
  oValue.setAttribute('aria-label', 'Valor');
  const oUnit = el('input', 'life-unit');
  oUnit.placeholder = 'Unidade';
  oUnit.maxLength = 20;
  oUnit.setAttribute('aria-label', 'Unidade');
  const oNote = el('input');
  oNote.placeholder = 'Texto da nota';
  oNote.maxLength = 2000;
  oNote.setAttribute('aria-label', 'Texto da nota');
  const oBtn = el('button', 'btn-primary', 'Registrar');
  oBtn.type = 'submit';
  oForm.append(kindSel, oName, oValue, oUnit, oNote, oBtn);
  otherBox.appendChild(oForm);
  card.appendChild(otherBox);

  function syncKind() {
    const metric = kindSel.value === 'metric';
    oName.placeholder = metric ? 'Nome (ex.: peso)' : 'Assunto (opcional)';
    oValue.classList.toggle('hidden', !metric);
    oUnit.classList.toggle('hidden', !metric);
    oNote.classList.toggle('hidden', metric);
  }
  kindSel.addEventListener('change', syncKind);
  syncKind();

  oForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = oName.value.trim();
    if (kindSel.value === 'metric') {
      const raw = oValue.value.trim().replace(',', '.');
      const value = Number(raw);
      if (!name || !raw || !Number.isFinite(value)) {
        say('Métrica precisa de nome e valor numérico.');
        return;
      }
      const entry = { kind: 'metric', name, value };
      const unit = oUnit.value.trim();
      if (unit) entry.unit = unit;
      if (await save(entry, `Métrica registrada: ${name} = ${fmtNumber(value)}${unit ? ` ${unit}` : ''}.`)) {
        oName.value = '';
        oValue.value = '';
        oUnit.value = '';
      }
    } else {
      const note = oNote.value.trim();
      if (!note) {
        say('Escreva o texto da nota.');
        return;
      }
      if (await save({ kind: 'note', name: name || 'nota', note }, 'Nota registrada.')) {
        oName.value = '';
        oNote.value = '';
      }
    }
  });

  // Resumo e registros de hoje
  const summaryBox = el('div', 'life-section');
  summaryBox.appendChild(el('div', 'life-label', 'Hoje'));
  const summary = el('div', 'life-summary', 'Carregando…');
  const list = el('div', 'list-stack');
  summaryBox.append(summary, list);
  card.appendChild(summaryBox);

  async function refresh() {
    const [todayRes, entriesRes, habitsRes] = await Promise.allSettled([
      api.getLifeToday(),
      api.getLifelog({ days: 1, limit: 50 }),
      api.getLifelog({ kind: 'habit', days: 30, limit: 100 }),
    ]);
    const failed = [todayRes, entriesRes, habitsRes].find((r) => r.status === 'rejected');
    if (failed) {
      if (failed.reason?.message?.includes('Autenticação')) {
        onAuthError();
        return;
      }
      say(`Registros indisponíveis: ${friendly(failed.reason)}`);
    }

    if (todayRes.status === 'fulfilled') {
      const t = todayRes.value;
      const sessions = Number(t.focus_sessions || 0);
      const habits = Array.isArray(t.habits_done) && t.habits_done.length ? t.habits_done.join(', ') : 'nenhum';
      summary.textContent =
        `Foco hoje: ${t.focus_minutes ?? 0} min (${sessions} ${sessions === 1 ? 'sessão' : 'sessões'})` +
        ` · Hábitos: ${habits}`;
    } else {
      summary.textContent = 'Resumo indisponível.';
    }

    list.innerHTML = '';
    if (entriesRes.status === 'fulfilled') {
      const entries = entriesRes.value.entries || [];
      if (!entries.length) list.appendChild(el('div', 'empty-state', 'Nenhum registro hoje.'));
      for (const entry of entries) {
        const row = el('div', 'row-item');
        const main = el('div', 'row-main');
        const meta = [fmtClock(entry.occurred_at)];
        if (entry.kind === 'note' && entry.name && entry.name !== 'nota') meta.push(entry.name);
        else if (entry.note && entry.kind !== 'note') meta.push(entry.note);
        main.append(el('div', 'row-title', entryTitle(entry)), el('div', 'row-meta', meta.join(' · ')));
        const del = el('button', 'btn-small btn-danger', '✕');
        del.type = 'button';
        del.title = 'Apagar registro';
        del.onclick = async () => {
          del.disabled = true;
          try {
            await api.deleteLifelog(entry.id);
            clearMsg();
            refresh();
          } catch (err) {
            del.disabled = false;
            handleError(err);
          }
        };
        row.append(main, del);
        list.appendChild(row);
      }
    }

    chips.innerHTML = '';
    if (habitsRes.status === 'fulfilled') {
      const seen = new Set();
      for (const entry of habitsRes.value.entries || []) {
        const name = (entry.name || '').trim();
        if (!name || seen.has(name.toLowerCase())) continue;
        seen.add(name.toLowerCase());
        const chip = el('button', 'chip', `✓ ${name}`);
        chip.type = 'button';
        chip.title = `Registrar "${name}" agora`;
        chip.onclick = () => save({ kind: 'habit', name }, `Hábito registrado: ${name}.`);
        chips.appendChild(chip);
        if (seen.size >= 5) break;
      }
    }
  }

  renderFocus();
  return { card, refresh };
}

export async function renderToday(onAuthError) {
  const view = document.getElementById('view-today');
  stopFocusTick();
  const seq = ++todayRenderSeq;
  view.innerHTML = '';
  // O card de registros fica no topo e falha sozinho, sem derrubar lembretes e tarefas
  const life = lifeCard(onAuthError);
  view.appendChild(life.card);
  life.refresh().catch(() => {});
  try {
    const data = await api.getToday();
    if (seq !== todayRenderSeq) return;
    const sections = [
      { label: `Hoje (${data.today.date})`, bucket: data.today },
      { label: `Amanhã (${data.tomorrow.date})`, bucket: data.tomorrow },
    ];

    for (const sec of sections) {
      const card = el('div', 'card');
      card.appendChild(el('h2', 'section-title', sec.label));
      const stack = el('div', 'list-stack');

      for (const rem of sec.bucket.reminders) {
        const row = el('div', 'row-item');
        const main = el('div', 'row-main');
        main.append(
          el('div', 'row-title', `⏰ ${rem.message}`),
          el('div', 'row-meta', `Lembrete às ${rem.remind_at.slice(11, 16)}`)
        );
        const doneBtn = el('button', 'btn-small btn-secondary', '✓');
        doneBtn.onclick = async () => {
          await api.patchReminder(rem.id, { status: 'done' });
          renderToday(onAuthError);
        };
        row.append(main, doneBtn);
        stack.appendChild(row);
      }

      for (const task of sec.bucket.tasks) {
        const row = el('div', 'row-item');
        const main = el('div', 'row-main');
        main.append(
          el('div', 'row-title', `✅ ${task.title}`),
          el('div', 'row-meta', 'Tarefa prevista')
        );
        const doneBtn = el('button', 'btn-small btn-secondary', '✓');
        doneBtn.onclick = async () => {
          await api.patchTask(task.id, { status: 'done' });
          renderToday(onAuthError);
        };
        row.append(main, doneBtn);
        stack.appendChild(row);
      }

      if (!sec.bucket.reminders.length && !sec.bucket.tasks.length) {
        stack.appendChild(el('div', 'empty-state', 'Nada agendado.'));
      }
      card.appendChild(stack);
      view.appendChild(card);
    }

    if (data.undated_tasks.length) {
      const card = el('div', 'card');
      card.appendChild(el('h2', 'section-title', 'Tarefas sem data'));
      const stack = el('div', 'list-stack');
      for (const task of data.undated_tasks) {
        const row = el('div', 'row-item');
        const main = el('div', 'row-main');
        main.appendChild(el('div', 'row-title', task.title));
        const doneBtn = el('button', 'btn-small btn-secondary', '✓');
        doneBtn.onclick = async () => {
          await api.patchTask(task.id, { status: 'done' });
          renderToday(onAuthError);
        };
        row.append(main, doneBtn);
        stack.appendChild(row);
      }
      card.appendChild(stack);
      view.appendChild(card);
    }
  } catch (err) {
    if (err.message.includes('Autenticação')) onAuthError();
    else if (seq === todayRenderSeq) {
      view.appendChild(el('div', 'empty-state', `Erro ao carregar lembretes e tarefas: ${err.message}`));
    }
  }
}

export async function renderTasks(onAuthError) {
  const view = document.getElementById('view-tasks');
  view.innerHTML = '';

  const taskCard = el('div', 'card');
  taskCard.appendChild(el('h2', 'section-title', 'Tarefas'));
  const tForm = el('form', 'inline-form');
  const tInput = el('input');
  tInput.placeholder = 'Nova tarefa...';
  tInput.required = true;
  const tDate = el('input');
  tDate.placeholder = 'hoje / amanhã / YYYY-MM-DD';
  tDate.style.maxWidth = '180px';
  const tBtn = el('button', 'btn-primary', 'Criar');
  tBtn.type = 'submit';
  tForm.append(tInput, tDate, tBtn);
  const tList = el('div', 'list-stack');
  taskCard.append(tForm, tList);

  const remCard = el('div', 'card');
  remCard.appendChild(el('h2', 'section-title', 'Lembretes (America/Sao_Paulo)'));
  const rForm = el('form', 'inline-form');
  const rMsg = el('input');
  rMsg.placeholder = 'Ex.: Tirar frango do freezer';
  rMsg.required = true;
  const rWhen = el('input');
  rWhen.placeholder = 'Ex.: amanhã às 08:00';
  rWhen.required = true;
  const rBtn = el('button', 'btn-primary', 'Salvar');
  rBtn.type = 'submit';
  rForm.append(rMsg, rWhen, rBtn);
  const rList = el('div', 'list-stack');
  remCard.append(rForm, rList);

  view.append(taskCard, remCard);

  async function refresh() {
    try {
      const [tData, rData] = await Promise.all([api.getTasks('all'), api.getReminders('all')]);
      tList.innerHTML = '';
      if (!tData.tasks.length) {
        tList.appendChild(el('div', 'empty-state', 'Nenhuma tarefa cadastrada.'));
      } else {
        for (const t of tData.tasks) {
          const row = el('div', 'row-item');
          const main = el('div', 'row-main');
          main.append(
            el('div', `row-title${t.status === 'done' ? ' done' : ''}`, t.title),
            el('div', 'row-meta', t.due_date ? `Data: ${t.due_date}` : 'Sem data')
          );
          const acts = el('div', 'row-actions');
          const tog = el('button', 'btn-small btn-secondary', t.status === 'done' ? 'Reabrir' : '✓ Concluir');
          tog.onclick = async () => {
            await api.patchTask(t.id, { status: t.status === 'done' ? 'pending' : 'done' });
            refresh();
          };
          const del = el('button', 'btn-small btn-danger', '✕');
          del.onclick = async () => {
            await api.deleteTask(t.id);
            refresh();
          };
          acts.append(tog, del);
          row.append(main, acts);
          tList.appendChild(row);
        }
      }

      rList.innerHTML = '';
      if (!rData.reminders.length) {
        rList.appendChild(el('div', 'empty-state', 'Nenhum lembrete cadastrado.'));
      } else {
        for (const r of rData.reminders) {
          const row = el('div', 'row-item');
          const main = el('div', 'row-main');
          main.append(
            el('div', `row-title${r.status === 'done' ? ' done' : ''}`, r.message),
            el('div', 'row-meta', r.remind_at)
          );
          const acts = el('div', 'row-actions');
          const tog = el('button', 'btn-small btn-secondary', r.status === 'done' ? 'Reabrir' : '✓');
          tog.onclick = async () => {
            await api.patchReminder(r.id, { status: r.status === 'done' ? 'pending' : 'done' });
            refresh();
          };
          const del = el('button', 'btn-small btn-danger', '✕');
          del.onclick = async () => {
            await api.deleteReminder(r.id);
            refresh();
          };
          acts.append(tog, del);
          row.append(main, acts);
          rList.appendChild(row);
        }
      }
    } catch (err) {
      if (err.message.includes('Autenticação')) onAuthError();
    }
  }

  tForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    await api.createTask(tInput.value.trim(), tDate.value.trim() || null);
    tInput.value = '';
    tDate.value = '';
    refresh();
  });

  rForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    await api.createReminder(rMsg.value.trim(), rWhen.value.trim());
    rMsg.value = '';
    rWhen.value = '';
    refresh();
  });

  await refresh();
}

export async function renderInventory(onAuthError) {
  const view = document.getElementById('view-inventory');
  view.innerHTML = '';

  const card = el('div', 'card');
  card.appendChild(el('h2', 'section-title', 'Estoque Doméstico'));

  const pills = el('div', 'filter-pills');
  const locs = [
    { id: '', label: 'Todos' },
    { id: 'geladeira', label: 'Geladeira' },
    { id: 'freezer', label: 'Freezer' },
    { id: 'armario', label: 'Armário' },
    { id: 'despensa', label: 'Despensa' },
  ];
  for (const loc of locs) {
    const b = el('button', `pill-btn${state.inventoryLocation === loc.id ? ' active' : ''}`, loc.label);
    b.type = 'button';
    b.onclick = () => {
      state.inventoryLocation = loc.id;
      renderInventory(onAuthError);
    };
    pills.appendChild(b);
  }
  card.appendChild(pills);

  const form = el('form', 'inline-form');
  const nameIn = el('input');
  nameIn.placeholder = 'Alimento (ex: Arroz)';
  nameIn.required = true;
  const locSel = el('select');
  for (const loc of locs.slice(1)) {
    const opt = el('option', '', loc.label);
    opt.value = loc.id;
    if (state.inventoryLocation === loc.id) opt.selected = true;
    locSel.appendChild(opt);
  }
  const qtyIn = el('input');
  qtyIn.type = 'number';
  qtyIn.step = 'any';
  qtyIn.min = '0';
  qtyIn.value = '1';
  qtyIn.style.maxWidth = '90px';
  const unitIn = el('input');
  unitIn.placeholder = 'Unidade';
  unitIn.value = 'unidade';
  unitIn.style.maxWidth = '110px';
  const addBtn = el('button', 'btn-primary', 'Salvar');
  addBtn.type = 'submit';
  form.append(nameIn, locSel, qtyIn, unitIn, addBtn);
  card.appendChild(form);

  const stack = el('div', 'list-stack');
  card.appendChild(stack);
  view.appendChild(card);

  async function refresh() {
    try {
      const data = await api.getInventory(state.inventoryLocation);
      stack.innerHTML = '';
      if (!data.items.length) {
        stack.appendChild(el('div', 'empty-state', 'Nenhum alimento registrado neste local.'));
        return;
      }
      for (const item of data.items) {
        const row = el('div', 'row-item');
        const main = el('div', 'row-main');
        main.append(
          el('div', 'row-title', item.name),
          el('div', 'row-meta', `${item.quantity} ${item.unit} · ${item.location}`)
        );
        const acts = el('div', 'row-actions');
        const minus = el('button', 'btn-small btn-secondary', '-');
        minus.onclick = async () => {
          await api.patchInventory(item.id, { quantity: Math.max(0, Number(item.quantity) - 1) });
          refresh();
        };
        const plus = el('button', 'btn-small btn-secondary', '+');
        plus.onclick = async () => {
          await api.patchInventory(item.id, { quantity: Number(item.quantity) + 1 });
          refresh();
        };
        const del = el('button', 'btn-small btn-danger', '✕');
        del.onclick = async () => {
          await api.deleteInventory(item.id);
          refresh();
        };
        acts.append(minus, plus, del);
        row.append(main, acts);
        stack.appendChild(row);
      }
    } catch (err) {
      if (err.message.includes('Autenticação')) onAuthError();
    }
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    await api.upsertInventory(
      nameIn.value.trim(),
      locSel.value,
      qtyIn.value || 1,
      unitIn.value.trim() || 'unidade'
    );
    nameIn.value = '';
    refresh();
  });

  await refresh();
}

export async function renderMemory(onAuthError) {
  const view = document.getElementById('view-memory');
  view.innerHTML = '';

  const card = el('div', 'card');
  card.appendChild(el('h2', 'section-title', 'Memória Factual'));

  const searchIn = el('input');
  searchIn.placeholder = 'Buscar fato ou referência...';
  searchIn.value = state.memoryQuery;
  card.appendChild(searchIn);

  const form = el('form', 'inline-form');
  const topicIn = el('input');
  topicIn.placeholder = 'Assunto (ex: Praia X)';
  topicIn.required = true;
  const factIn = el('input');
  factIn.placeholder = 'Fato (ex: Saída 12)';
  factIn.required = true;
  const saveBtn = el('button', 'btn-primary', 'Guardar');
  saveBtn.type = 'submit';
  form.append(topicIn, factIn, saveBtn);
  card.appendChild(form);

  const stack = el('div', 'list-stack');
  card.appendChild(stack);
  view.appendChild(card);

  async function refresh() {
    try {
      const data = await api.getMemory(state.memoryQuery);
      stack.innerHTML = '';
      if (!data.memories.length) {
        stack.appendChild(el('div', 'empty-state', 'Nenhuma memória encontrada.'));
        return;
      }
      for (const m of data.memories) {
        const row = el('div', 'row-item');
        const main = el('div', 'row-main');
        main.append(
          el('div', 'row-title', m.topic),
          el('div', 'row-meta', m.fact)
        );
        const acts = el('div', 'row-actions');
        const editBtn = el('button', 'btn-small btn-secondary', 'Editar');
        editBtn.onclick = async () => {
          const updatedFact = window.prompt(`Editar fato para "${m.topic}":`, m.fact);
          if (updatedFact !== null && updatedFact.trim()) {
            await api.patchMemory(m.id, { fact: updatedFact.trim() });
            refresh();
          }
        };
        const delBtn = el('button', 'btn-small btn-danger', '✕');
        delBtn.onclick = async () => {
          await api.deleteMemory(m.id);
          refresh();
        };
        acts.append(editBtn, delBtn);
        row.append(main, acts);
        stack.appendChild(row);
      }
    } catch (err) {
      if (err.message.includes('Autenticação')) onAuthError();
    }
  }

  searchIn.addEventListener('input', () => {
    state.memoryQuery = searchIn.value;
    refresh();
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    await api.createMemory(topicIn.value.trim(), factIn.value.trim());
    topicIn.value = '';
    factIn.value = '';
    refresh();
  });

  await refresh();
}

const RUN_STATUS = { ok: 'ok', error: 'erro', not_configured: 'sem IA', running: 'em andamento' };

function fmtStamp(iso) {
  if (!iso) return '—';
  return `${iso.slice(8, 10)}/${iso.slice(5, 7)} ${iso.slice(11, 19)}`;
}

function infoRow(label, value) {
  const row = el('div', 'row-item');
  const main = el('div', 'row-main');
  main.append(el('div', 'row-meta', label), el('div', 'row-title', String(value)));
  row.appendChild(main);
  return row;
}

// Painel somente leitura: saúde, alertas pendentes e últimos turnos
export async function renderDiagnostics(onAuthError) {
  const view = document.getElementById('view-diagnostics');
  view.innerHTML = '';
  try {
    const data = await api.getDiagnostics();
    const h = data.health;

    const healthCard = el('div', 'card');
    healthCard.appendChild(el('h2', 'section-title', 'Saúde do sistema'));
    const hStack = el('div', 'list-stack');
    hStack.append(
      infoRow('IA', h.llm_configured ? 'configurada' : 'desligada (sem GEMINI_API_KEY)'),
      infoRow(
        'Vigia',
        h.watchdog_enabled
          ? `ligado · último ciclo ${h.watchdog_last_tick ? fmtStamp(h.watchdog_last_tick) : 'ainda não rodou'}`
          : 'desligado'
      ),
      infoRow('Turnos na última hora', `${h.chat_runs_last_hour} (${h.chat_errors_last_hour} com erro)`),
      infoRow('Erros nas últimas 24 h', h.chat_errors_24h),
      infoRow('Turnos travados', h.stuck_runs),
      infoRow('Alertas pendentes', h.pending_alerts),
      infoRow('Confirmações aguardando', h.pending_actions)
    );
    hStack.appendChild(
      el(
        'div',
        h.problems.length ? 'diag-problems' : 'empty-state',
        h.problems.length ? `Atenção: ${h.problems.join('; ')}` : 'Nenhum problema detectado.'
      )
    );
    healthCard.appendChild(hStack);
    view.appendChild(healthCard);

    const alertCard = el('div', 'card');
    alertCard.appendChild(el('h2', 'section-title', 'Alertas pendentes'));
    const aStack = el('div', 'list-stack');
    for (const a of data.alerts) {
      const row = el('div', 'row-item');
      const main = el('div', 'row-main');
      main.append(
        el('div', 'row-title', `🔔 ${a.title}`),
        el('div', 'row-meta diag-pre', a.message),
        el('div', 'row-meta', `${a.rule} · ${fmtStamp(a.created_at)}`)
      );
      row.appendChild(main);
      aStack.appendChild(row);
    }
    if (!data.alerts.length) aStack.appendChild(el('div', 'empty-state', 'Nenhum alerta pendente.'));
    alertCard.appendChild(aStack);
    view.appendChild(alertCard);

    const runCard = el('div', 'card');
    runCard.appendChild(el('h2', 'section-title', 'Últimos 20 turnos'));
    const rStack = el('div', 'list-stack');
    for (const r of data.runs) {
      const row = el('div', 'row-item');
      const main = el('div', 'row-main');
      const tools = r.tool_calls.map((c) => `${c.ok ? '✓' : '✗'} ${c.tool}`).join(', ') || 'nenhuma';
      main.append(
        el(
          'div',
          `row-title diag-status-${r.status}`,
          `${fmtStamp(r.started_at)} · ${r.agent_id || '—'} · ${RUN_STATUS[r.status] || r.status}`
        ),
        el(
          'div',
          'row-meta',
          `${r.trigger} · ${r.route_reason || '—'} · modelo ${r.model_used || '—'} · ` +
            `${r.latency_ms ?? '—'} ms · tools: ${tools}`
        )
      );
      if (r.error) main.appendChild(el('div', 'row-meta diag-error', r.error));
      row.appendChild(main);
      rStack.appendChild(row);
    }
    if (!data.runs.length) rStack.appendChild(el('div', 'empty-state', 'Nenhum turno registrado.'));
    runCard.appendChild(rStack);
    view.appendChild(runCard);
  } catch (err) {
    if (err.message.includes('Autenticação')) onAuthError();
    else view.appendChild(el('div', 'empty-state', `Erro ao carregar o diagnóstico: ${err.message}`));
  }
}

export async function renderTab(tab, onAuthError) {
  state.activeTab = tab;
  if (tab !== 'today') stopFocusTick();
  if (tab === 'shopping') return renderShopping(onAuthError);
  if (tab === 'today') return renderToday(onAuthError);
  if (tab === 'tasks') return renderTasks(onAuthError);
  if (tab === 'inventory') return renderInventory(onAuthError);
  if (tab === 'memory') return renderMemory(onAuthError);
  if (tab === 'diagnostics') return renderDiagnostics(onAuthError);
}
