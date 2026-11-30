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
};
