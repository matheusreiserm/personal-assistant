export class AuthRequiredError extends Error {}

async function request(path, options = {}) {
  const res = await fetch(path, {
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
    ...options,
  });

  if (res.status === 401) {
    throw new AuthRequiredError('Autenticação necessária');
  }

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(detailMessage(data.detail) || `Erro HTTP ${res.status}`);
  }
  return data;
}

// FastAPI devolve detail como texto ou, na validação (422), como lista de erros
function detailMessage(detail) {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => (d && d.msg) || String(d)).join('; ');
  }
  return '';
}

function query(params) {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `?${s}` : '';
}

export const api = {
  authStatus: () => request('/api/auth/status'),
  login: (pin) => request('/api/auth/login', { method: 'POST', body: JSON.stringify({ pin }) }),
  getPersonas: () => request('/api/personas'),
  setActivePersona: (persona_id) =>
    request('/api/personas/active', { method: 'PUT', body: JSON.stringify({ persona_id }) }),
  getChat: () => request('/api/chat'),
  sendChat: (message) => request('/api/chat', { method: 'POST', body: JSON.stringify({ message }) }),
  confirmPending: (id) => request(`/api/pending-actions/${id}/confirm`, { method: 'POST' }),
  cancelPending: (id) => request(`/api/pending-actions/${id}/cancel`, { method: 'POST' }),

  getAlerts: () => request('/api/alerts'),
  ackAlert: (id) => request(`/api/alerts/${id}/ack`, { method: 'POST' }),
  dismissAlert: (id) => request(`/api/alerts/${id}/dismiss`, { method: 'POST' }),
  snoozeAlert: (id, preset) =>
    request(`/api/alerts/${id}/snooze`, { method: 'POST', body: JSON.stringify({ preset }) }),
  getDiagnostics: () => request('/api/diagnostics'),

  getShopping: () => request('/api/shopping'),
  addShopping: (name, quantity = '1') =>
    request('/api/shopping', { method: 'POST', body: JSON.stringify({ name, quantity }) }),
  patchShopping: (id, body) =>
    request(`/api/shopping/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteShopping: (id) => request(`/api/shopping/${id}`, { method: 'DELETE' }),
  clearShoppingChecked: () =>
    request('/api/shopping/clear', {
      method: 'POST',
      body: JSON.stringify({ only_checked: true, confirmed: true }),
    }),

  getToday: () => request('/api/today'),
  getTasks: (status = 'all') => request(`/api/tasks?status=${encodeURIComponent(status)}`),
  createTask: (title, due_date = null) =>
    request('/api/tasks', { method: 'POST', body: JSON.stringify({ title, due_date }) }),
  patchTask: (id, body) =>
    request(`/api/tasks/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteTask: (id) => request(`/api/tasks/${id}`, { method: 'DELETE' }),

  getReminders: (status = 'all') => request(`/api/reminders?status=${encodeURIComponent(status)}`),
  createReminder: (message, remind_at) =>
    request('/api/reminders', { method: 'POST', body: JSON.stringify({ message, remind_at }) }),
  patchReminder: (id, body) =>
    request(`/api/reminders/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteReminder: (id) => request(`/api/reminders/${id}`, { method: 'DELETE' }),

  getInventory: (location = '') =>
    request(`/api/inventory${location ? `?location=${encodeURIComponent(location)}` : ''}`),
  upsertInventory: (name, location, quantity, unit = 'unidade') =>
    request('/api/inventory', {
      method: 'POST',
      body: JSON.stringify({ name, location, quantity: Number(quantity), unit, mode: 'set' }),
    }),
  patchInventory: (id, body) =>
    request(`/api/inventory/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteInventory: (id) => request(`/api/inventory/${id}`, { method: 'DELETE' }),

  getMemory: (q = '') =>
    request(`/api/memory${q ? `?q=${encodeURIComponent(q)}` : ''}`),
  createMemory: (topic, fact) =>
    request('/api/memory', { method: 'POST', body: JSON.stringify({ topic, fact }) }),
  patchMemory: (id, body) =>
    request(`/api/memory/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteMemory: (id) => request(`/api/memory/${id}`, { method: 'DELETE' }),

  getAgents: () => request('/api/agents'),

  // Registros de vida: hábitos, foco, métricas e notas
  getLifelog: ({ kind, name, days, limit } = {}) =>
    request(`/api/lifelog${query({ kind, name, days, limit })}`),
  addLifelog: (entry) => request('/api/lifelog', { method: 'POST', body: JSON.stringify(entry) }),
  deleteLifelog: (id) => request(`/api/lifelog/${id}`, { method: 'DELETE' }),
  getLifeStats: ({ kind, name, days } = {}) =>
    request(`/api/lifelog/stats${query({ kind, name, days })}`),
  getLifeToday: () => request('/api/lifelog/today'),
};
