const _telegramSwitchSection = switchSection;
switchSection = function () {
  _telegramSwitchSection();
  document.getElementById('telegramSection').style.display =
    document.getElementById('sectionSelect').value === 'telegram' ? 'block' : 'none';
};

function telegramMessage(message, error = false) {
  const target = document.getElementById('telegramMessage');
  target.className = 'status ' + (error ? 'error' : 'success');
  target.textContent = message;
}

async function telegramRequest(route) {
  const response = await fetch(route, { method: 'POST' });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Falha ao comunicar com o Telegram.');
  return result;
}

function telegramUnlockStoreName() {
  if (!confirm('Corrigir o nome da loja usado nos alertas?')) return;
  const input = document.getElementById('storeName');
  input.readOnly = false;
  input.focus();
}

async function telegramSaveStoreName() {
  const input = document.getElementById('storeName');
  if (input.readOnly) {
    telegramMessage('Use Corrigir nome antes de alterar uma loja já configurada.', true);
    return;
  }
  const name = input.value.trim();
  if (!name) { telegramMessage('Informe o nome da loja.', true); return; }
  try {
    const response = await fetch('/telegram/store-name', {
      method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: new URLSearchParams({name, confirm: '1'}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Falha ao salvar nome da loja.');
    input.value = result.name;
    input.readOnly = true;
    document.getElementById('storeNameUnlock').style.display = 'inline-block';
    telegramMessage('Nome da loja salvo para os próximos alertas.');
    if (document.getElementById('hubStatus')) {
      setTimeout(() => { location.hash = 'telegram'; location.reload(); }, 700);
    }
  } catch (error) { telegramMessage(error.message, true); }
}

async function telegramSavePolicy() {
  const start = document.getElementById('quietStart').value;
  const end = document.getElementById('quietEnd').value;
  if ((start && !end) || (!start && end) || (start && start === end)) {
    telegramMessage('Informe dois horários diferentes ou deixe ambos vazios.', true);
    return;
  }
  try {
    const response = await fetch('/telegram/policy', {
      method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: new URLSearchParams({notify_attention: document.getElementById('notifyAttention').checked ? '1' : '0',
                                 quiet_hours_start: start, quiet_hours_end: end}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Falha ao salvar preferências.');
    telegramMessage('Preferências de alerta salvas.');
  } catch (error) { telegramMessage(error.message, true); }
}

async function telegramStart() {
  try {
    const result = await telegramRequest('/telegram/pair');
    document.getElementById('telegramPairDetails').style.display = 'block';
    document.getElementById('telegramBotName').textContent =
      'Adicione @' + result.bot_username + ' ao grupo privado do cliente.';
    document.getElementById('telegramCommand').value = result.command;
    telegramMessage('Envie o comando no grupo e clique em Verificar grupo.');
  } catch (error) { telegramMessage(error.message, true); }
}

async function telegramCheck() {
  try {
    const result = await telegramRequest('/telegram/check');
    if (result.status === 'waiting') {
      telegramMessage('Comando ainda não encontrado no grupo. Envie-o e tente novamente.');
      return;
    }
    telegramMessage('Grupo ' + result.title + ' vinculado e mensagem de teste entregue.');
    setTimeout(() => { location.hash = 'telegram'; location.reload(); }, 700);
  } catch (error) { telegramMessage(error.message, true); }
}

async function telegramTest() {
  try {
    await telegramRequest('/telegram/test');
    telegramMessage('Mensagem de teste entregue ao grupo vinculado.');
  } catch (error) { telegramMessage(error.message, true); }
}

async function telegramDisconnect() {
  if (!confirm('Desvincular este grupo e desativar os alertas desta instalação?')) return;
  try {
    await telegramRequest('/telegram/disconnect');
    telegramMessage('Grupo desvinculado. Alertas desativados.');
    setTimeout(() => { location.hash = 'telegram'; location.reload(); }, 700);
  } catch (error) { telegramMessage(error.message, true); }
}

async function telegramHubUnbind() {
  if (!confirm('Desvincular este grupo e interromper os alertas desta loja?')) return;
  try {
    await telegramRequest('/telegram/hub-unbind');
    telegramMessage('Grupo desvinculado. Recarregando para gerar um novo link.');
    setTimeout(() => { location.hash = 'telegram'; location.reload(); }, 700);
  } catch (error) { telegramMessage(error.message, true); }
}

if (location.hash === '#telegram') {
  document.getElementById('sectionSelect').value = 'telegram';
  switchSection();
}

if (document.getElementById('hubStatus')) {
  setInterval(async () => {
    const current = document.getElementById('hubStatus');
    if (!current || current.dataset.linked === '1') return;
    try {
      const response = await fetch('/telegram/hub-status');
      const data = await response.json();
      if (response.ok && data.linked) {
        current.dataset.linked = '1';
        current.textContent = 'Grupo vinculado: ' + (data.chat_title || 'Grupo privado') + '. Alertas e revisões estão ativos.';
        const link = document.querySelector('.hub-link');
        if (link) link.style.display = 'none';
      }
    } catch (_) { /* A próxima consulta tentará novamente. */ }
  }, 5000);
}
