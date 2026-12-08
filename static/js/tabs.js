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

export async function renderToday(onAuthError) {
  const view = document.getElementById('view-today');
  view.innerHTML = '';
  try {
    const data = await api.getToday();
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
  if (tab === 'shopping') return renderShopping(onAuthError);
  if (tab === 'today') return renderToday(onAuthError);
  if (tab === 'tasks') return renderTasks(onAuthError);
  if (tab === 'inventory') return renderInventory(onAuthError);
  if (tab === 'memory') return renderMemory(onAuthError);
  if (tab === 'diagnostics') return renderDiagnostics(onAuthError);
}
