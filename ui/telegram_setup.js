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

if (location.hash === '#telegram') {
  document.getElementById('sectionSelect').value = 'telegram';
  switchSection();
}
