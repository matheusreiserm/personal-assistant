let savedVoice = false;
try {
  savedVoice = localStorage.getItem('assistant_voice_enabled') === 'true';
} catch {}

export const state = {
  activeTab: 'chat',
  geminiConfigured: true,
  inventoryLocation: '',
  memoryQuery: '',
  activePersona: null,
  personas: [],
  voiceEnabled: savedVoice,
  // id do agente -> nome exibido no selo do chat (vazio se /api/agents falhar)
  agentNames: {},
};
