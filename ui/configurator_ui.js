/* Presentation layer for the local configurator. Existing camera actions remain in setup_server.py. */
(() => {
  const main = document.querySelector('main');
  const sectionSelect = document.getElementById('sectionSelect');
  const form = document.getElementById('cameraForm');
  const formTitle = document.getElementById('formTitle');
  const cameraId = document.getElementById('cameraId');
  const cameraName = document.getElementById('cameraName');
  const videoSource = document.getElementById('source');
  const sourceType = document.getElementById('sourceType');
  const sourceTypeLabel = document.getElementById('sourceTypeLabel');
  const analysis = document.getElementById('analysisSettings');
  const coordinates = document.getElementById('coordinatesPanel');
  const recording = document.getElementById('recordingSettings');
  const preview = document.getElementById('previewSection');
  const previewImage = document.getElementById('preview');
  const actions = form.querySelector(':scope > .actions');
  if (!main || !form || !analysis || !preview || !actions) return;

  // Keep the original selector for existing behavior, while presenting the sections visibly.
  const navigation = document.createElement('nav');
  navigation.className = 'primary-nav';
  navigation.setAttribute('aria-label', 'Navegação principal');
  navigation.innerHTML = `
    <button type="button" data-section="registered">Câmeras cadastradas</button>
    <button type="button" data-section="register">Adicionar câmera</button>
    <a href="/cases">Ocorrências</a>
    <button type="button" data-section="telegram">Telegram</button>`;
  sectionSelect.previousElementSibling.style.display = 'none';
  sectionSelect.style.display = 'none';
  main.querySelector("a[href='/cases']")?.remove();
  main.insertBefore(navigation, sectionSelect);

  const sourcePanel = document.createElement('section');
  sourcePanel.id = 'sourceStep';
  sourcePanel.className = 'wizard-panel';
  sourcePanel.innerHTML = '<div class="step-heading"><span class="step-number">01</span><div><h3>Fonte e conexão</h3><p>Identifique a câmera, informe os dados da fonte e confirme que há vídeo.</p></div></div>';
  const sourceNodes = [];
  for (let node = formTitle.nextElementSibling; node && node !== analysis; node = node.nextElementSibling) {
    sourceNodes.push(node);
  }
  form.insertBefore(sourcePanel, analysis);
  sourceNodes.forEach(node => sourcePanel.appendChild(node));

  const nameLabel = cameraName.previousElementSibling;
  const nameStatus = document.getElementById('nameStatus');
  const heading = sourcePanel.querySelector('.step-heading');
  heading.after(nameLabel, cameraName, nameStatus);
  sourceType.after(Object.assign(document.createElement('p'), {
    id: 'sourceHelp', className: 'source-help',
  }));

  const connectionState = document.createElement('p');
  connectionState.id = 'connectionState';
  connectionState.className = 'connection-state';
  connectionState.setAttribute('role', 'status');
  const testButton = document.getElementById('testConnectionButton');
  const testStatus = document.getElementById('status');
  testButton.after(testStatus, connectionState);
  const sourceActions = document.createElement('div');
  sourceActions.className = 'step-actions';
  sourceActions.innerHTML = '<button type="button" class="wizard-next" data-go-step="2">Continuar para áreas <span aria-hidden="true">→</span></button>';
  sourcePanel.appendChild(sourceActions);

  // RTSP fields were separate label/input nodes. Pair them for a compact desktop grid.
  const ipControls = document.getElementById('ipControls');
  const ipNodes = Array.from(ipControls.children);
  for (let index = 0; index < ipNodes.length; index += 2) {
    const label = ipNodes[index];
    const input = ipNodes[index + 1];
    if (!label || !input || label.tagName !== 'LABEL') continue;
    const field = document.createElement('label');
    field.className = 'network-field';
    field.textContent = label.textContent;
    field.appendChild(input);
    label.replaceWith(field);
  }

  const areasPanel = document.createElement('section');
  areasPanel.id = 'areasStep';
  areasPanel.className = 'wizard-panel';
  areasPanel.innerHTML = '<div class="step-heading"><span class="step-number">02</span><div><h3>Áreas e detecções</h3><p>Confira a imagem e escolha o que deve ser observado em cada região.</p></div></div>';
  const areaLayout = document.createElement('div');
  areaLayout.className = 'area-layout';
  const areaEditor = document.createElement('div');
  areaEditor.className = 'area-editor';
  areaEditor.append(analysis, coordinates);
  const previewColumn = document.createElement('div');
  previewColumn.className = 'preview-column';
  previewColumn.appendChild(preview);
  areaLayout.append(areaEditor, previewColumn);
  areasPanel.appendChild(areaLayout);
  const areaActions = document.createElement('div');
  areaActions.className = 'step-actions';
  areaActions.innerHTML = '<button type="button" class="secondary" data-go-step="1">Voltar</button><button type="button" class="wizard-next" data-go-step="3">Revisar configuração <span aria-hidden="true">→</span></button>';
  areasPanel.appendChild(areaActions);
  form.appendChild(areasPanel);

  const reviewPanel = document.createElement('section');
  reviewPanel.id = 'reviewStep';
  reviewPanel.className = 'wizard-panel';
  reviewPanel.innerHTML = '<div class="step-heading"><span class="step-number">03</span><div><h3>Revisar e salvar</h3><p>Confira a câmera, as áreas e os tempos de gravação antes de aplicar.</p></div></div><div id="configurationSummary" class="configuration-summary"></div>';
  reviewPanel.append(recording, actions);
  const reviewBack = document.createElement('div');
  reviewBack.className = 'step-actions';
  reviewBack.innerHTML = '<button type="button" class="secondary" data-go-step="2">Voltar às áreas</button>';
  reviewPanel.insertBefore(reviewBack, recording);
  form.appendChild(reviewPanel);

  const steps = document.createElement('div');
  steps.className = 'step-navigation';
  steps.setAttribute('role', 'group');
  steps.setAttribute('aria-label', 'Etapas do cadastro');
  steps.innerHTML = `
    <button type="button" data-step="1"><span>1</span> Fonte</button>
    <button type="button" data-step="2"><span>2</span> Áreas</button>
    <button type="button" data-step="3"><span>3</span> Revisão</button>`;
  formTitle.after(steps);

  let activeStep = 1;
  const panels = [sourcePanel, areasPanel, reviewPanel];
  const sourceHelp = document.getElementById('sourceHelp');
  const sourceDescriptions = {
    ip: 'RTSP: o VIGIL.AI busca o vídeo diretamente na câmera ou em um canal do NVR.',
    rtmp_push: 'Envio RTMP: o VIGIL.AI gera um endereço para você configurar na câmera.',
    rtmp: 'Leitura RTMP/RTMPS: informe o endereço de um vídeo já publicado em outro servidor.',
  };

  function connected() {
    return Boolean(window.__vigilPreviewAllowed || cameraId.value);
  }

  function refreshSummary() {
    const names = Array.from(document.querySelectorAll('#zoneList .zone-chip'))
      .map(chip => chip.textContent.replace(/^Área \d+: /, '').trim());
    const selected = sourceType.selectedOptions[0]?.textContent || 'Fonte de vídeo';
    const summary = document.getElementById('configurationSummary');
    summary.replaceChildren();
    for (const [label, value] of [
      ['Câmera', cameraName.value.trim() || 'Sem nome'],
      ['Fonte', selected],
      ['Áreas', names.length ? names.join(', ') : 'Nenhuma área definida'],
    ]) {
      const item = document.createElement('div');
      const caption = document.createElement('span');
      const content = document.createElement('strong');
      caption.textContent = label;
      content.textContent = value;
      item.append(caption, content);
      summary.appendChild(item);
    }
  }

  function refreshState() {
    sourceHelp.textContent = sourceDescriptions[sourceType.value] || '';
    const pushStatus = document.getElementById('rtmpPublishStatus');
    const message = sourceType.value === 'rtmp_push' ? pushStatus.textContent : testStatus.textContent;
    const ready = connected();
    const legacySource = Boolean(cameraId.value && videoSource.value &&
      !/^(rtsp|rtsps|rtmp|rtmps):\/\//i.test(videoSource.value));
    connectionState.classList.toggle('is-ready', ready);
    connectionState.classList.toggle('is-error', legacySource || (!ready && Boolean(message) &&
      (sourceType.value === 'rtmp_push' ? pushStatus.classList : testStatus.classList).contains('error')));
    connectionState.textContent = legacySource ? 'Fonte antiga não suportada. Use Revisão para excluir este cadastro e adicionar uma câmera RTSP ou RTMP.' :
      cameraId.value ? 'Fonte cadastrada. Confira as áreas; a prévia depende da câmera estar online.' :
      ready ? 'Vídeo confirmado. Continue para configurar as áreas.' :
      message || (sourceType.value === 'rtmp_push' ? 'Gere o endereço e aguarde a câmera enviar vídeo.' : 'Teste a conexão para liberar as áreas.');
    steps.querySelectorAll('[data-step]').forEach(button => {
      const number = Number(button.dataset.step);
      button.classList.toggle('is-active', number === activeStep);
      button.disabled = number > 1 && !ready;
      button.setAttribute('aria-current', number === activeStep ? 'step' : 'false');
    });
  }

  function setStep(number) {
    if (number > 1 && !connected()) {
      activeStep = 1;
      connectionState.classList.add('needs-test');
      refreshState();
      connectionState.scrollIntoView({block: 'nearest', behavior: 'smooth'});
      return;
    }
    connectionState.classList.remove('needs-test');
    activeStep = number;
    panels.forEach((panel, index) => {
      panel.style.display = index + 1 === number ? 'grid' : 'none';
    });
    if (number !== 2) {
      clearInterval(window.previewPollTimer);
      clearTimeout(window.previewRetryTimer);
      previewImage.removeAttribute('src');
    } else if (window.__vigilPreviewAllowed && videoSource.value) {
      window.loadPreview();
    }
    if (number === 3) refreshSummary();
    refreshState();
    steps.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  }

  function syncNavigation() {
    const section = sectionSelect.value === 'edit' ? 'registered' : sectionSelect.value;
    navigation.querySelectorAll('[data-section]').forEach(button => {
      button.classList.toggle('is-active', button.dataset.section === section);
      button.setAttribute('aria-current', button.dataset.section === section ? 'page' : 'false');
    });
  }

  navigation.addEventListener('click', event => {
    const button = event.target.closest('[data-section]');
    if (!button) return;
    sectionSelect.value = button.dataset.section;
    sectionSelect.dispatchEvent(new Event('change', {bubbles: true}));
    syncNavigation();
  });
  steps.addEventListener('click', event => {
    const button = event.target.closest('[data-step]');
    if (button && !button.disabled) setStep(Number(button.dataset.step));
  });
  form.addEventListener('click', event => {
    const button = event.target.closest('[data-go-step]');
    if (button) setStep(Number(button.dataset.goStep));
  });

  const previousSwitchSection = window.switchSection;
  window.switchSection = function () {
    const result = previousSwitchSection();
    syncNavigation();
    return result;
  };
  const previousShowEditFields = window.showEditFields;
  window.showEditFields = function (editing) {
    const result = previousShowEditFields(editing);
    setStep(editing ? 2 : 1);
    syncNavigation();
    return result;
  };
  const previousOpenCamera = window.openCamera;
  window.openCamera = function (index) {
    const result = previousOpenCamera(index);
    setStep(2);
    syncNavigation();
    return result;
  };
  const previousSetMonitoringView = window.setMonitoringView;
  window.setMonitoringView = function (visible) {
    const result = previousSetMonitoringView(visible);
    if (!visible && activeStep > 1 && !cameraId.value) setStep(1);
    refreshState();
    return result;
  };
  const previousLoadPreview = window.loadPreview;
  window.loadPreview = function () {
    if (activeStep !== 2) return;
    return previousLoadPreview();
  };
  const previousUpdateSourceMode = window.updateSourceMode;
  let selectedSourceType = sourceType.value;
  window.updateSourceMode = function () {
    const changed = selectedSourceType !== sourceType.value;
    const result = previousUpdateSourceMode();
    if (changed && !cameraId.value) {
      window.previewToken = '';
      window.setMonitoringView(false);
      setStep(1);
    }
    selectedSourceType = sourceType.value;
    refreshState();
    return result;
  };

  for (const id of ['rtspUser', 'rtspPassword', 'rtspHost', 'rtspPort', 'rtspPath', 'rtmpUrl', 'vendor', 'channel', 'stream', 'protocol']) {
    const field = document.getElementById(id);
    const invalidate = () => {
      if (!cameraId.value && window.__vigilPreviewAllowed) {
        window.previewToken = '';
        window.setMonitoringView(false);
        testStatus.textContent = '';
        testStatus.style.display = 'none';
        refreshState();
      }
    };
    field.addEventListener('input', invalidate);
    field.addEventListener('change', invalidate);
  }

  for (const element of [testStatus, document.getElementById('rtmpPublishStatus')]) {
    new MutationObserver(refreshState).observe(element, {subtree: true, childList: true, attributes: true, attributeFilter: ['class']});
  }
  cameraName.addEventListener('input', refreshSummary);
  sourceType.addEventListener('change', refreshSummary);

  setStep(1);
  syncNavigation();
})();
