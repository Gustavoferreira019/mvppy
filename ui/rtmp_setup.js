/* Registration flow for cameras that publish RTMP into VIGIL.AI. */
(() => {
  const panel = document.getElementById('rtmpPushControls');
  const details = document.getElementById('rtmpPublishDetails');
  const keyInput = document.getElementById('rtmpKey');
  const hostInput = document.getElementById('rtmpPublishHost');
  const addressInput = document.getElementById('rtmpPublishUrl');
  const pushStatus = document.getElementById('rtmpPublishStatus');
  const linkedPanel = document.getElementById('linkedRtmpAddress');
  const linkedAddress = document.getElementById('linkedRtmpValue');
  let pollTimer = null;

  function showPushStatus(message, kind = '') {
    pushStatus.textContent = message;
    pushStatus.className = `status ${kind}`;
    pushStatus.style.display = 'block';
  }

  function publishUrl(key) {
    const host = hostInput.value.trim();
    if (!/^[a-zA-Z0-9.-]+$/.test(host)) return '';
    return `rtmp://${host}:1935/live/${key}`;
  }

  function updateAddress() {
    const address = publishUrl(keyInput.value);
    addressInput.value = address;
    linkedAddress.value = address;
    if (keyInput.value && !address) showPushStatus('Informe um IP ou nome de rede válido para este computador.', 'error');
  }

  async function post(path, values) {
    const response = await fetch(path, {
      method: 'POST',
      headers: {'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'},
      body: new URLSearchParams(values).toString(),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Falha de comunicação com o receptor RTMP.');
    return data;
  }

  function stopPolling() {
    clearTimeout(pollTimer);
    pollTimer = null;
  }

  function cancelPending() {
    stopPolling();
    const key = keyInput.value;
    if (key && !document.getElementById('cameraId').value) {
      post('/rtmp/cancel', {key}).catch(() => {});
    }
    keyInput.value = '';
    details.style.display = 'none';
    addressInput.value = '';
  }

  async function checkRtmpStatus() {
    stopPolling();
    const key = keyInput.value;
    if (!key || sourceType.value !== 'rtmp_push' || document.getElementById('sectionSelect').value !== 'register') return;
    try {
      const result = await post('/rtmp/status', {key});
      if (result.status === 'ready') {
        const wasVisible = window.__vigilPreviewAllowed;
        window.previewToken = result.preview_token;
        showPushStatus(result.message, 'success');
        status.style.display = 'none';
        setMonitoringView(true);
        if (!wasVisible) loadPreview();
        pollTimer = setTimeout(checkRtmpStatus, 60000);
      } else {
        showPushStatus(result.message || 'Aguardando transmissão da câmera...');
        pollTimer = setTimeout(checkRtmpStatus, 2500);
      }
    } catch (error) {
      showPushStatus(error.message || 'Não foi possível consultar a transmissão.', 'error');
      pollTimer = setTimeout(checkRtmpStatus, 5000);
    }
  }

  window.createRtmpChannel = async function () {
    const name = document.getElementById('cameraName').value.trim();
    nameStatus.style.display = 'none';
    if (!name) {
      nameStatus.textContent = 'Informe o nome da câmera antes de gerar o endereço.';
      nameStatus.className = 'status error';
      nameStatus.style.display = 'block';
      return;
    }
    if (!/^[a-zA-Z0-9.-]+$/.test(hostInput.value.trim())) {
      showPushStatus('Informe o IP ou nome de rede deste computador.', 'error');
      details.style.display = 'block';
      return;
    }
    const button = document.getElementById('createRtmpChannelButton');
    button.disabled = true;
    try {
      if (keyInput.value) cancelPending();
      const result = await post('/rtmp/enroll', {name});
      keyInput.value = result.key;
      source.value = result.source;
      updateAddress();
      details.style.display = 'block';
      showPushStatus('Endereço criado. Ative a transmissão RTMP no aplicativo da câmera.');
      checkRtmpStatus();
    } catch (error) {
      showPushStatus(error.message || 'Não foi possível criar o canal RTMP.', 'error');
      details.style.display = 'block';
    } finally {
      button.disabled = false;
    }
  };

  window.copyRtmpAddress = async function () {
    updateAddress();
    if (!addressInput.value) return;
    try {
      await navigator.clipboard.writeText(addressInput.value);
      showPushStatus('Endereço copiado. Cole no aplicativo da câmera.');
    } catch (_) {
      addressInput.select();
      document.execCommand('copy');
      showPushStatus('Endereço selecionado para copiar.');
    }
  };

  hostInput.addEventListener('input', updateAddress);
  const originalUpdateSourceMode = updateSourceMode;
  updateSourceMode = function () {
    if (lastSourceType === 'rtmp_push' && sourceType.value !== 'rtmp_push') cancelPending();
    originalUpdateSourceMode();
    const isPush = sourceType.value === 'rtmp_push';
    panel.style.display = isPush && !document.getElementById('cameraId').value ? 'grid' : 'none';
    document.getElementById('testConnectionButton').style.display = isPush ? 'none' : '';
  };

  const originalSyncSource = syncSource;
  syncSource = function () {
    if (sourceType.value !== 'rtmp_push') originalSyncSource();
  };

  const originalOpenCamera = openCamera;
  openCamera = function (index) {
    originalOpenCamera(index);
    const camera = registeredCameras[index];
    if (camera && camera.source_type === 'rtmp_push') {
      sourceType.value = 'rtmp_push';
      lastSourceType = 'rtmp_push';
      keyInput.value = camera.rtmp_key || '';
      updateAddress();
      document.getElementById('linkedSourceValue').value = 'Canal RTMP recebido pelo VIGIL.AI';
      linkedPanel.style.display = 'block';
      panel.style.display = 'none';
    } else {
      keyInput.value = '';
      linkedPanel.style.display = 'none';
    }
  };

  const originalShowEditFields = showEditFields;
  showEditFields = function (editing) {
    originalShowEditFields(editing);
    panel.style.display = !editing && sourceType.value === 'rtmp_push' ? 'grid' : 'none';
    linkedPanel.style.display = editing && sourceType.value === 'rtmp_push' ? 'block' : 'none';
    document.getElementById('testConnectionButton').style.display = editing || sourceType.value === 'rtmp_push' ? 'none' : '';
  };

  const originalResetNewCamera = resetNewCamera;
  resetNewCamera = function () {
    cancelPending();
    originalResetNewCamera();
    linkedPanel.style.display = 'none';
  };

  const originalSwitchSection = switchSection;
  switchSection = function () {
    originalSwitchSection();
    if (document.getElementById('sectionSelect').value === 'register' &&
        sourceType.value === 'rtmp_push' && keyInput.value && !pollTimer) checkRtmpStatus();
  };

  const originalTestConnection = testConnection;
  testConnection = function () {
    if (sourceType.value === 'rtmp_push') return checkRtmpStatus();
    return originalTestConnection();
  };

  updateSourceMode();
})();
