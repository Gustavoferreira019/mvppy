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
    <button type="button" data-section="telegram">Telegram</button>
    <button type="button" data-section="activation">Ativação da loja</button>`;
  sectionSelect.previousElementSibling.style.display = 'none';
  sectionSelect.style.display = 'none';
  main.querySelector("a[href='/cases']")?.remove();
  main.insertBefore(navigation, sectionSelect);

  const activation = document.createElement('section');
  activation.id = 'activationSection';
  activation.className = 'wizard-panel';
  activation.hidden = true;
  activation.innerHTML = `
    <div><h2>Ativação da loja</h2><p id="activationState" role="status">Carregando checklist…</p></div>
    <div><h3>Cobertura das câmeras</h3><ul id="activationRoles"></ul></div>
    <fieldset id="activationChecks">
      <legend>Teste presencial do instalador</legend>
      <label><input type="checkbox" id="activationTrajectory"> Validei o percurso da entrada até a saída, passando pelos produtos e pelo totem.</label>
      <label><input type="checkbox" id="activationDirection"> Testei os cruzamentos nas portas e confirmei que o sistema distinguiu entrada de saída.</label>
      <label><input type="checkbox" id="activationLighting"> A iluminação é suficiente em todo o horário de funcionamento, inclusive à noite.</label>
      <label><input type="checkbox" id="activationSignage"> A placa de aviso de monitoramento está instalada.</label>
      <button type="button" class="secondary" data-activation="checks">Salvar checklist</button>
    </fieldset>
    <div class="activation-scenes"><h3>Cenas de teste</h3>
      <p id="activationScenesHelp"></p>
      <p id="activationScenesState" role="status"></p>
      <div class="actions"><button type="button" class="secondary" data-activation="scenes/start">Iniciar cenas de teste</button></div>
      <table id="activationScenes" hidden><thead><tr><th>Saída</th><th>Câmera</th><th>Itens</th><th>Resultado</th><th>Cena</th></tr></thead><tbody></tbody></table>
    </div>
    <div class="activation-telegram"><h3>Entrega pelo Telegram</h3>
      <p id="activationTelegram"></p>
      <div class="actions">
        <button type="button" class="secondary" data-activation="test">Enviar clipe de teste</button>
        <button type="button" class="secondary" data-activation="status">Atualizar checklist</button>
      </div>
    </div>
    <div class="actions"><button type="button" class="primary" data-activation="enable">Ativar loja</button></div>
    <p id="activationMessage" role="status"></p>`;
  main.appendChild(activation);
  const activationChecks = activation.querySelector('#activationChecks');
  const trajectory = activation.querySelector('#activationTrajectory');
  const direction = activation.querySelector('#activationDirection');
  const lighting = activation.querySelector('#activationLighting');
  const signage = activation.querySelector('#activationSignage');
  const sceneRows = activation.querySelector('#activationScenes tbody');
  const sceneNames = {paid: 'Com pagamento', unpaid: 'Sem pagamento'};
  const severityNames = {review: 'Revisar', attention: 'Atenção'};
  // Same wording as the case list (setup_server.py).
  const reasonNames = {totem_nao_observado: 'totem não observado', tempo_no_totem_curto: 'tempo no totem curto',
    possivel_ocultacao: 'possível ocultação', mao_na_bolsa: 'mão na mochila/bolsa', associacao_incerta: 'associação incerta'};
  let activationData;
  let activationBusy = false;

  function paintScenes(data) {
    const scenes = data.scenes;
    const settings = scenes.settings;
    const button = activation.querySelector('[data-activation="scenes/start"]');
    button.textContent = scenes.started_at ? 'Recomeçar cenas de teste' : 'Iniciar cenas de teste';
    activation.querySelector('#activationScenesHelp').textContent =
      `Com o teste iniciado, faça ${settings.paid} cena(s) pegando um produto e pagando no Totem por pelo menos ` +
      `o tempo mínimo, e ${settings.unpaid} pegando um produto e saindo sem pagar. Use um produto que o sistema ` +
      'reconhece (garrafa ou copo, por exemplo). Cada saída aparece abaixo com o resultado do sistema; indique ' +
      `qual cena ela foi. Aprovado: nenhuma cena com pagamento abre caso e pelo menos ${scenes.min_unpaid_cases} ` +
      `das ${settings.unpaid} sem pagamento abrem. Durante o teste não há alertas.`;
    const paid = scenes.paid, unpaid = scenes.unpaid;
    const progress = `Com pagamento: ${paid.done} de ${paid.required} (${paid.cases} abriram caso) · ` +
      `Sem pagamento: ${unpaid.done} de ${unpaid.required} (${unpaid.cases} abriram caso).`;
    activation.querySelector('#activationScenesState').textContent = !scenes.started_at
      ? (data.trajectory_approved ? 'Teste ainda não iniciado.' : 'Salve os testes de percurso para liberar as cenas.')
      : scenes.passed ? 'Aprovado. ' + progress
      : scenes.failed ? 'Reprovado: revise as áreas Totem e Saída e recomece o teste. ' + progress
      : (scenes.running ? 'Em andamento. ' : '') + progress;
    const table = activation.querySelector('#activationScenes');
    table.hidden = !scenes.outcomes.length;
    sceneRows.replaceChildren();
    for (const outcome of scenes.outcomes) {
      const row = document.createElement('tr');
      const time = new Date(outcome.exit_at * 1000).toLocaleTimeString('pt-BR');
      const result = outcome.case
        ? 'Caso ' + (severityNames[outcome.severity] || '') + (outcome.reasons.length ? ' · ' + outcome.reasons.map(reason => reasonNames[reason] || reason).join(', ') : '')
        : 'Sem caso';
      for (const text of [time, outcome.camera || '', String(outcome.items ?? ''), result]) {
        const cell = document.createElement('td');
        cell.textContent = text;
        row.append(cell);
      }
      const cell = document.createElement('td');
      const select = document.createElement('select');
      select.dataset.visit = outcome.visit_id;
      select.disabled = !scenes.running;
      for (const [value, label] of [['', '—'], ['paid', sceneNames.paid], ['unpaid', sceneNames.unpaid]]) {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = label;
        option.selected = (scenes.labels[outcome.visit_id] || '') === value;
        select.append(option);
      }
      cell.append(select);
      row.append(cell);
      sceneRows.append(row);
    }
  }

  function updateActivationControls() {
    const valid = trajectory.checked && direction.checked;
    const approved = activationData?.trajectory_approved;
    const site = activationData?.site || {};
    const siteChanged = lighting.checked !== Boolean(site.lighting) || signage.checked !== Boolean(site.signage);
    const siteReady = lighting.checked && signage.checked;
    activationChecks.disabled = activationBusy || !activationData?.coverage_complete;
    activation.querySelector('[data-activation="checks"]').disabled = !valid || (approved && !siteChanged);
    activation.querySelector('[data-activation="scenes/start"]').disabled = activationBusy || !approved ||
      activationData?.active;
    activation.querySelector('[data-activation="test"]').disabled = activationBusy ||
      !activationData?.telegram_linked || activationData.telegram_test === 'confirmed';
    activation.querySelector('[data-activation="status"]').disabled = activationBusy;
    activation.querySelector('[data-activation="enable"]').disabled = activationBusy ||
      !activationData?.coverage_complete || activationData.active ||
      (!valid && !approved) || activationData.telegram_test !== 'confirmed' ||
      !activationData.scenes?.passed || !siteReady;
  }

  function paintActivation(data) {
    if (data.coverage_revision !== activationData?.coverage_revision || data.trajectory_approved) {
      trajectory.checked = direction.checked = data.trajectory_approved;
    }
    if (!activationData || JSON.stringify(data.site) !== JSON.stringify(activationData.site)) {
      lighting.checked = Boolean(data.site?.lighting);
      signage.checked = Boolean(data.site?.signage);
    }
    activationData = data;
    paintScenes(data);
    activation.querySelector('#activationState').textContent = data.active ? 'Ativa' :
      data.scenes?.running ? 'Em teste de cenas (sem alertas)' :
      data.telegram_test === 'unavailable' ? 'Validação do Telegram temporariamente indisponível' :
      data.coverage_complete ? 'Aguardando conclusão do checklist' : 'Em configuração';
    const labels = {entrance: 'Entrada', products: 'Produtos', checkout: 'Totem', exit: 'Saída'};
    const roles = activation.querySelector('#activationRoles');
    roles.replaceChildren();
    for (const [key, label] of Object.entries(labels)) {
      const row = document.createElement('li');
      const heading = document.createElement('strong');
      const detail = document.createElement('span');
      heading.textContent = label;
      const sources = data.roles[key];
      row.dataset.covered = Boolean(sources.length);
      detail.textContent = sources.length ? sources.map(item => item.camera + ' · ' + item.area).join(', ') :
        (key === 'entrance' || key === 'exit' ? 'Configure a área e a seta de uma porta.' : 'Configure uma área em uma câmera habilitada.');
      row.append(heading, detail);
      roles.append(row);
    }
    if (!data.analysis_enabled) {
      activation.querySelector('#activationState').textContent = 'Habilite a análise e o rastreamento para ativar.';
    }
    const descriptions = {
      unlinked: 'Vincule o grupo na aba Telegram e indique a conta responsável pela revisão.',
      untested: 'Envie o clipe de teste ao grupo vinculado.',
      pending: 'O responsável deve abrir o clipe e tocar em “Confirmar revisão do teste”. Depois, atualize o checklist aqui.',
      confirmed: 'O responsável confirmou a revisão do clipe no grupo vinculado.',
      unavailable: 'O serviço Telegram está indisponível. Atualize o checklist quando a conexão voltar.'
    };
    activation.querySelector('#activationTelegram').textContent =
      descriptions[data.telegram_test] || descriptions.untested;
  }

  async function requestActivation(action, extra = {}) {
    if (activationBusy) return;
    activationBusy = true;
    updateActivationControls();
    const message = activation.querySelector('#activationMessage');
    message.textContent = '';
    try {
      const submitted = {coverage_revision: activationData?.coverage_revision,
        trajectory: trajectory.checked, direction: direction.checked,
        lighting: lighting.checked, signage: signage.checked, ...extra};
      const options = action === 'status' ? {cache: 'no-store'} : {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify(submitted)};
      const response = await fetch('/activation/' + action, options);
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Falha ao consultar a ativação.');
      paintActivation(data);
      if (action === 'checks') message.textContent = 'Checklist do instalador salvo.';
      if (action === 'enable') message.textContent = 'Ativação salva.';
      if (action === 'scenes/start') message.textContent = 'Teste de cenas iniciado. As saídas aparecem em alguns segundos.';
    } catch (error) {
      message.textContent = error.message || 'Falha ao consultar a ativação.';
    } finally {
      activationBusy = false;
      updateActivationControls();
    }
  }

  activation.addEventListener('click', event => {
    const button = event.target.closest('[data-activation]');
    if (button) requestActivation(button.dataset.activation);
  });
  activationChecks.addEventListener('change', updateActivationControls);
  sceneRows.addEventListener('change', event => {
    const select = event.target.closest('select[data-visit]');
    if (select) requestActivation('scenes/label', {visit_id: select.dataset.visit, kind: select.value});
  });
  // While the scene test runs, new exits show up without reloading the page.
  setInterval(() => {
    if (!activation.hidden && activationData?.scenes?.running && !activationBusy) requestActivation('status');
  }, 5000);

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
  const doorEditor = document.createElement('section');
  doorEditor.className = 'form-panel door-editor';
  doorEditor.hidden = true;
  doorEditor.innerHTML = `
    <h3>Porta</h3>
    <p id="door-progress" role="status"></p>
    <div class="actions">
      <button type="button" class="secondary" data-door="edit">Configurar Entrada e Saída</button>
      <button type="button" class="secondary" data-door="back">Voltar para Entrada</button>
      <button type="button" class="secondary" data-door="back-area">Voltar para área</button>
      <button type="button" class="secondary" data-door="edit-exit">Editar Saída</button>
      <button type="button" class="secondary" data-door="reuse">Reaproveitar área da entrada</button>
      <button type="button" class="secondary" data-door="undo">Desfazer desenho</button>
      <button type="button" class="secondary" data-door="skip">Pular entrada</button>
      <button type="button" class="secondary" data-door="cancel">Cancelar edição da porta</button>
      <button type="button" data-door="confirm">Confirmar área</button>
      <button type="button" data-door="finish">Concluir porta</button>
    </div>`;
  areaEditor.append(analysis, coordinates, doorEditor);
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
  let doorDraft = null;
  let doorDirection = 'entrance';
  let doorStage = 'area';
  let doorCandidate = null;
  let sharedDoorArea = false;
  let dragStart = null;
  const zoneType = document.getElementById('zoneType');
  const zoneCanvas = document.getElementById('zone');
  const doorProgress = document.getElementById('door-progress');
  const doorButtons = Object.fromEntries(Array.from(doorEditor.querySelectorAll('[data-door]'))
    .map(button => [button.dataset.door, button]));
  const directionName = {entrance: 'Entrada', exit: 'Saída'};

  function selectedDoor() {
    const zone = configuredZones[currentZoneIndex()];
    return zone?.type === 'door' ? zone : null;
  }

  function showDoorEditor(message) {
    const door = selectedDoor();
    doorEditor.hidden = !door;
    areaEditor.classList.toggle('editing-door', Boolean(door));
    zoneType.disabled = Boolean(doorDraft);
    if (!door) return;
    const editing = Boolean(doorDraft);
    const drawing = editing && doorStage !== 'review';
    for (const button of Object.values(doorButtons)) button.hidden = true;
    doorButtons.edit.hidden = editing;
    doorButtons.cancel.hidden = !editing;
    doorButtons.back.hidden = !editing || (doorDirection === 'entrance' && doorStage !== 'review');
    doorButtons.reuse.hidden = !drawing || doorDirection !== 'exit' || !doorDraft?.entrance?.arrow;
    doorButtons.undo.hidden = !drawing;
    doorButtons.undo.disabled = !doorCandidate;
    doorButtons['back-area'].hidden = !drawing || doorStage !== 'arrow';
    doorButtons['edit-exit'].hidden = !editing || doorStage !== 'review';
    doorButtons.skip.hidden = !drawing;
    doorButtons.skip.textContent = 'Pular ' + directionName[doorDirection].toLowerCase();
    doorButtons.skip.disabled = doorDirection === 'exit' && !doorDraft?.entrance?.arrow;
    doorButtons.confirm.hidden = !drawing;
    doorButtons.confirm.disabled = !doorCandidate;
    doorButtons.confirm.textContent = doorStage === 'area' ? 'Confirmar área' : 'Confirmar sentido';
    doorButtons.finish.hidden = !editing || doorStage !== 'review';
    if (message) doorProgress.textContent = message;
    else if (!editing) {
      const directions = door.directions || {};
      doorProgress.textContent = Object.keys(directions).length
        ? Object.keys(directions).map(direction => directionName[direction]).join(' e ')
        : 'Configure pelo menos um sentido para esta porta.';
    } else if (doorStage === 'review') {
      doorProgress.textContent = 'Confira as setas e conclua a porta. Salve a câmera para aplicar a alteração.';
    } else {
      doorProgress.textContent = directionName[doorDirection] + (doorStage === 'area'
        ? ' · Arraste na imagem para desenhar a área e confirme.'
        : ' · Arraste de onde a pessoa vem para onde ela vai. Mantenha a seta dentro da área.');
    }
  }

  function beginDoorDirection(direction) {
    doorDirection = direction;
    doorStage = 'area';
    doorCandidate = doorDraft[direction]?.coordinates?.slice() || null;
    dragStart = null;
    showDoorEditor();
    drawZone();
  }

  function reuseEntranceArea() {
    const {coordinates: bounds, arrow: [ax, ay, bx, by]} = doorDraft.entrance;
    doorDraft.exit = {coordinates: bounds.slice(), arrow: [bx, by, ax, ay]};
    doorCandidate = bounds.slice();
    doorStage = 'area';
    sharedDoorArea = true;
  }

  function confirmDoorStep() {
    if (doorStage === 'area') {
      const previous = doorDraft[doorDirection];
      const sameArea = JSON.stringify(previous?.coordinates) === JSON.stringify(doorCandidate);
      doorDraft[doorDirection] = {coordinates: doorCandidate};
      doorCandidate = sameArea ? previous?.arrow || null : null;
      doorStage = 'arrow';
    } else {
      doorDraft[doorDirection].arrow = doorCandidate;
      if (doorDirection === 'entrance') {
        beginDoorDirection('exit');
        if (sharedDoorArea) {
          reuseEntranceArea();
          showDoorEditor();
          drawZone();
        }
        return;
      }
      doorCandidate = null;
      doorStage = 'review';
    }
    showDoorEditor();
    drawZone();
  }

  doorEditor.addEventListener('click', event => {
    const button = event.target.closest('[data-door]');
    if (!button || button.disabled) return;
    const door = selectedDoor();
    switch (button.dataset.door) {
      case 'edit':
        doorDraft = JSON.parse(JSON.stringify(door.directions || {}));
        sharedDoorArea = Boolean(doorDraft.entrance && doorDraft.exit &&
          JSON.stringify(doorDraft.entrance.coordinates) === JSON.stringify(doorDraft.exit.coordinates) &&
          JSON.stringify(doorDraft.entrance.arrow.slice(2).concat(doorDraft.entrance.arrow.slice(0, 2))) ===
            JSON.stringify(doorDraft.exit.arrow));
        beginDoorDirection('entrance');
        return;
      case 'back':
        beginDoorDirection('entrance');
        return;
      case 'back-area':
        beginDoorDirection(doorDirection);
        return;
      case 'edit-exit':
        beginDoorDirection('exit');
        return;
      case 'reuse':
        reuseEntranceArea();
        break;
      case 'undo':
        doorCandidate = null;
        break;
      case 'skip':
        delete doorDraft[doorDirection];
        sharedDoorArea = false;
        if (doorDirection === 'entrance') {
          beginDoorDirection('exit');
          return;
        }
        doorCandidate = null;
        doorStage = 'review';
        break;
      case 'confirm':
        confirmDoorStep();
        return;
      case 'finish': {
        const directions = Object.fromEntries(Object.entries(doorDraft).filter(([, value]) => value.arrow));
        if (!Object.keys(directions).length) {
          showDoorEditor('Confirme pelo menos um sentido antes de concluir.');
          return;
        }
        if (directions.entrance && directions.exit &&
            JSON.stringify(directions.entrance.coordinates) === JSON.stringify(directions.exit.coordinates)) {
          const [ax, ay, bx, by] = directions.entrance.arrow;
          const [cx, cy, dx, dy] = directions.exit.arrow;
          if ((bx - ax) * (dx - cx) + (by - ay) * (dy - cy) >= 0) {
            showDoorEditor('Na mesma área, Entrada e Saída precisam apontar para lados opostos. Volte e confira as setas.');
            return;
          }
        }
        door.directions = directions;
        door.coordinates = (directions.entrance || directions.exit).coordinates;
        door.coordinates.forEach((value, index) => {
          form.elements[['x1', 'y1', 'x2', 'y2'][index]].value = value;
        });
        doorDraft = null;
        syncZones();
        break;
      }
      case 'cancel':
        doorDraft = null;
        doorCandidate = null;
        dragStart = null;
        break;
    }
    showDoorEditor();
    drawZone();
  });

  function pointerPoint(event) {
    const bounds = zoneCanvas.getBoundingClientRect();
    const clamp = value => Math.max(0, Math.min(1, value));
    return [clamp((event.clientX - bounds.left) / bounds.width),
            clamp((event.clientY - bounds.top) / bounds.height)];
  }

  // Door drawings are handled here before the legacy rectangle editor sees the mouse event.
  for (const type of ['mousedown', 'mouseup']) {
    zoneCanvas.addEventListener(type, event => {
      if (!selectedDoor()) return;
      event.stopImmediatePropagation();
      if (!doorDraft || doorStage === 'review' || event.button !== 0) return;
      if (type === 'mousedown') {
        dragStart = pointerPoint(event);
        return;
      }
      if (!dragStart) return;
      const [ax, ay] = dragStart;
      const [bx, by] = pointerPoint(event);
      dragStart = null;
      if (doorStage === 'area') {
        if (Math.abs(ax - bx) < .01 || Math.abs(ay - by) < .01) {
          showDoorEditor('Desenhe uma área maior.');
          return;
        }
        doorCandidate = [Math.min(ax, bx), Math.min(ay, by), Math.max(ax, bx), Math.max(ay, by)];
      } else {
        const [x1, y1, x2, y2] = doorDraft[doorDirection].coordinates;
        const inside = (x, y) => x >= x1 && x <= x2 && y >= y1 && y <= y2;
        if (!inside(ax, ay) || !inside(bx, by) || Math.hypot(bx - ax, by - ay) < .01) {
          showDoorEditor('Desenhe uma seta com as duas pontas dentro da área.');
          return;
        }
        doorCandidate = [ax, ay, bx, by];
      }
      if (doorDirection === 'exit') sharedDoorArea = false;
      showDoorEditor();
      drawZone();
    }, true);
  }
  zoneCanvas.addEventListener('mouseleave', () => { dragStart = null; });

  function drawDoorGate(gate, direction, name) {
    const {width, height} = zoneCanvas;
    const ctx = zoneCanvas.getContext('2d');
    const [x1, y1, x2, y2] = gate.coordinates.map((value, index) => value * (index % 2 ? height : width));
    ctx.save();
    ctx.strokeStyle = ctx.fillStyle = direction === 'entrance' ? '#2e90fa' : '#f04438';
    ctx.lineWidth = 2;
    ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
    if (gate.arrow) {
      const [ax, ay, bx, by] = gate.arrow.map((value, index) => value * (index % 2 ? height : width));
      const angle = Math.atan2(by - ay, bx - ax);
      const nx = -Math.sin(angle), ny = Math.cos(angle);
      const mx = (ax + bx) / 2, my = (ay + by) / 2;
      const diagonal = Math.hypot(width, height);
      ctx.save();
      ctx.beginPath();
      ctx.rect(x1, y1, x2 - x1, y2 - y1);
      ctx.clip();
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(mx - nx * diagonal, my - ny * diagonal);
      ctx.lineTo(mx + nx * diagonal, my + ny * diagonal);
      ctx.stroke();
      ctx.restore();
      const offset = 6;
      const endX = bx + nx * offset, endY = by + ny * offset;
      ctx.beginPath();
      ctx.moveTo(ax + nx * offset, ay + ny * offset);
      ctx.lineTo(endX, endY);
      ctx.lineTo(endX - 10 * Math.cos(angle - .55), endY - 10 * Math.sin(angle - .55));
      ctx.moveTo(endX, endY);
      ctx.lineTo(endX - 10 * Math.cos(angle + .55), endY - 10 * Math.sin(angle + .55));
      ctx.stroke();
      ctx.font = 'bold 13px sans-serif';
      ctx.fillText(name + ' · ' + directionName[direction], Math.max(2, x1), Math.max(14, y1 - (direction === 'entrance' ? 20 : 5)));
    }
    ctx.restore();
  }

  const originalDrawZone = window.drawZone;
  window.drawZone = function () {
    originalDrawZone();
    for (const zone of configuredZones) {
      if (zone.type !== 'door') continue;
      const editing = zone === selectedDoor() && doorDraft;
      const directions = editing ? {...doorDraft} : zone.directions || {};
      if (editing && doorCandidate && doorStage !== 'review') {
        directions[doorDirection] = doorStage === 'area'
          ? {coordinates: doorCandidate}
          : {...doorDraft[doorDirection], arrow: doorCandidate};
      }
      for (const [direction, gate] of Object.entries(directions)) drawDoorGate(gate, direction, zone.name || 'Porta');
    }
  };
  const originalSelectZone = window.selectZone;
  window.selectZone = function (index, syncCurrent) {
    const result = originalSelectZone(index, syncCurrent);
    showDoorEditor();
    return result;
  };
  const originalSetZones = window.setZones;
  window.setZones = function (zones) {
    doorDraft = null;
    doorCandidate = null;
    dragStart = null;
    return originalSetZones(zones);
  };
  zoneType.addEventListener('change', () => showDoorEditor());
  analysis.addEventListener('click', event => {
    if (doorDraft && event.target.closest('.zone-chip, #addZoneButton, #removeZoneButton')) {
      event.stopImmediatePropagation();
      showDoorEditor('Conclua ou cancele a edição desta porta antes de trocar de área.');
    }
  }, true);

  function doorsReady() {
    if (doorDraft) {
      showDoorEditor('Conclua ou cancele a edição desta porta antes de continuar.');
      return false;
    }
    const incomplete = configuredZones.findIndex(zone =>
      zone.type === 'door' && !Object.keys(zone.directions || {}).length);
    if (incomplete < 0) return true;
    window.selectZone(incomplete);
    showDoorEditor('Configure pelo menos um sentido para esta porta antes de continuar.');
    return false;
  }

  const originalValidateSave = window.validateSave;
  window.validateSave = function () {
    if (!doorsReady()) {
      setStep(2);
      return false;
    }
    return originalValidateSave();
  };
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
    if (number === 3 && !doorsReady()) return;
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
    const showActivation = section === 'activation';
    if (showActivation && activation.hidden) requestActivation('status');
    activation.hidden = !showActivation;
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
