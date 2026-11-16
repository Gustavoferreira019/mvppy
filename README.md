# VIGIL.AI — Alpha 0.3.3

VIGIL.AI é um protótipo de vigilância inteligente para executar localmente, receber vídeo de câmeras, detectar pessoas e objetos configurados em áreas nomeadas e salvar clipes de eventos com metadados de análise. Esta documentação descreve o estado da versão Alpha para desenvolvedores e para quem precisa preparar uma instalação de teste.

Para discutir o comportamento do produto e as decisões pendentes com os sócios, consulte as [regras de negócio da Alpha 0.3.2](docs/negocio/REGRAS-DE-NEGOCIO-ALPHA-0.3.2.md).

Para medir tamanho e fidelidade de vídeo sem alterar o gravador, use o [benchmark de compressão](docs/desenvolvimento/BENCHMARK-COMPRESSAO.md).

## O que existe nesta versão

- Captura de câmera de rede por RTSP e leitura de streams RTMP/RTMPS.
- Cadastro de várias câmeras e canais no mesmo arquivo de configuração.
- Vínculo exclusivo de uma fonte: depois que uma câmera IP, NVR ou canal é cadastrado, ela fica reservada até o cadastro ser excluído.
- Painel local para cadastrar, editar, testar e excluir fontes, com indicação do estado de cada fonte.
- Cadastro de câmeras que enviam RTMP para o receptor integrado e de streams RTMP/RTMPS já publicados em outro servidor.
- Configuração visual de áreas nomeadas por câmera em coordenadas normalizadas de 0 a 1.
- Detecção configurável de pessoas e objetos comuns do modelo COCO com YOLOv8, gerando eventos quando uma detecção entra na zona.
- Buffer anterior e gravação posterior ao evento, com vídeo MP4 e metadados JSON.
- Recarga da configuração em runtime: alterações salvas no painel são percebidas pelo processo de monitoramento sem reiniciar o serviço.
- Inicialização segura: o núcleo começa sem nenhuma câmera e só processa fontes presentes em `capture.cameras` e marcadas como ativas. O campo legado `capture.source` não inicia uma fonte sozinho.
- Prévia no painel, estado offline e aviso quando a fonte está sendo utilizada pelo monitoramento.

## Configuração de detecção por câmera

A tela de edição de cada câmera agora possui dois blocos de análise:

- **Detecções monitoradas**, organizadas em Pessoas, Volumes pessoais e Objetos comuns. A seleção fica salva no cadastro daquela câmera.
- **Áreas monitoradas**, com nome e tipo (Área de interesse, Produtos, Caixa, Entrada ou Saída). A área é desenhada sobre a prévia e armazenada em coordenadas normalizadas.

O núcleo executa uma inferência com a união das classes usadas pelas câmeras e filtra os eventos de entrada em áreas conforme o perfil de cada uma. As classes necessárias às regras do piloto (pessoa, volumes pessoais e `pilot.product_classes`) também entram na inferência. Cada câmera possui seu próprio rastreador local, reiniciado se a fonte reconectar. Os eventos informam `camera_id`, `zone_id`, `zone_name`, `track_id` local e, quando possível, um `visit_id` temporário.

## Piloto de ocorrências entre câmeras

O modelo OpenVINO `person-reidentification-retail-0287` extrai uma descrição visual da pessoa. `tracking/visits.py` combina essa descrição com tempo e presença simultânea para associar rastros locais de câmeras diferentes a uma visita temporária. Empates e associações fracas permanecem separados e são marcados como incertos. O ID não identifica civilmente uma pessoa e pode errar quando roupa, luz ou ângulo mudam.

`events/interactions.py` observa objetos genéricos que o YOLO consegue detectar em uma área do tipo **Produtos**: garrafa, copo, notebook e celular. Movimento após proximidade de uma pessoa gera uma hipótese de retirada; proximidade estável de outra pessoa gera hipótese de transferência; objeto visível sem pessoa pode indicar devolução ou item deixado para trás. O desaparecimento de um objeto perto de uma bolsa gera hipótese de ocultação. Essas regras não reconhecem latas, SKUs, produtos pequenos, mãos, pagamento ou ocultação em roupas.

`events/visit_rules.py` acumula o tempo observado no tipo **Caixa** por item, reiniciando a contagem para um novo item. Quando a pessoa deixa a área **Saída** e não reaparece por 3 segundos, o motor pode abrir um caso se o item ainda estiver associado a ela e não houver passagem observada no caixa, o tempo observado for menor que `pilot.minimum_checkout_seconds` ou houver hipótese de ocultação. Um caso é sempre **possível ocorrência para revisão**, nunca confirmação de furto. A câmera de saída precisa continuar conectada; o desaparecimento da imagem não prova que a pessoa cruzou a porta.

`recording/continuous.py` mantém um buffer temporário por câmera na resolução recebida e com até 30 fps efetivos, em segmentos H.264 de até 10 segundos e por até 15 minutos (`pilot.segment_seconds`, `retention_seconds`). `recording/video_writer.py` usa o FFmpeg do pacote `imageio-ffmpeg` com x264 CRF 20 e preset `veryfast`; a captura ainda passa por JPEG antes da gravação, portanto há recompressão e possível perda de detalhes. O vídeo final usa a cadência observada, limitada a 30 fps, e a resolução recebida; não amplia artificialmente a imagem. Quando a saída abre um caso, `recording/cases.py` cria **um clipe centrado no instante da saída observada**. A duração padrão solicitada é 30 segundos: 15 antes e 15 depois. O configurador permite ajustar a duração total de 2 a 60 segundos por câmera. A metade posterior é aguardada sem bloquear o monitoramento, e o caso pendente é persistido para sobreviver a reinícios. O sistema preserva apenas os segmentos necessários ao clipe. Se faltar imagem, o intervalo indisponível fica registrado em `caso.json` (`evidence_gaps`). O caso fica em `events/clips/cases/C-.../` com `caso.json`, `originais/` e `evidencia.mp4`. Este clipe **não é a visita completa**.

No pacote Windows, esse diretório fica dentro de `core/events/clips`; em desenvolvimento, fica em `events/clips` na raiz do projeto. Clipes comuns, segmentos temporários e casos usam a mesma raiz absoluta definida por `recording.output_dir`.

O painel tem **Revisar ocorrências** em `/cases`: mostra indícios, estado do vídeo, download do clipe, exportação completa sob demanda, preservação e exclusão manual. A classificação humana pode ser **Possível furto**, **Furto confirmado pelo revisor**, **Alarme falso** ou **Inconclusivo**; ela fica em `revisao.json` sem alterar o caso produzido pelo algoritmo. `recording/review.py` aplica a retenção ao iniciar o núcleo e depois a cada hora: 7 dias após classificar alarme falso, 90 dias após confirmar furto, 30 dias após o evento para os demais. `pilot.case_retention_days` ajusta os prazos. Casos preservados manualmente e casos com envio ao Telegram ainda pendente não expiram. Incidentes comuns por área expiram após `recording.incident_retention_days` (30 dias por padrão). A exclusão manual cancela envios ainda pendentes, mas uma requisição já em andamento pode chegar ao Telegram; mensagens já entregues e gravações do DVR/NVR permanecem. A exportação ZIP contém `evidencia.mp4`, segmentos originais do caso, JSONs, `RESUMO.txt` e `manifesto.json` com SHA-256. Os hashes verificam alterações posteriores à exportação e não autenticam a origem do vídeo.

O envio ao Telegram é opcional e começa desligado. Para o piloto, cada instalação usa **um bot próprio e um grupo privado do cliente**; o número de telefone não é um destino da API. Crie o bot com o BotFather e forneça o token a **ambos os processos** por meio da variável de ambiente `VIGILAI_TELEGRAM_BOT_TOKEN` antes de iniciar o launcher. Por exemplo, no PowerShell que iniciará o programa: `$env:VIGILAI_TELEGRAM_BOT_TOKEN = 'token-do-bot'`. O token não deve ser colocado no YAML ou versionado. Na aba **Telegram**, gere um código, adicione o bot ao grupo, envie o comando mostrado (`/vincular@NomeDoBot CODIGO`) dentro desse grupo e clique em **Verificar grupo**. O painel valida o token, confirma que o bot consegue escrever no grupo e grava apenas `chat_id` e nome do grupo em `config/config.yaml`; **Enviar mensagem de teste** confirma o destino. Desvincular limpa o destino e desativa os avisos. O bot deve ser exclusivo desta instalação: `getUpdates` é usado para localizar o comando, portanto várias instalações compartilhando o mesmo token podem disputar mensagens. Em nuvem, injete o token pelo gerenciador de segredos do ambiente; uma instância central multicliente exigirá roteamento e isolamento próprios.

O sistema manda um aviso ao abrir o caso e, após gravar a metade posterior, envia **o clipe da ocorrência**, se tiver até 8 MB. Acima desse teto interno, envia orientação para consultar o arquivo no painel local. As mensagens não incluem identificação civil nem afirmam que houve furto. Alertas antigos da fila não são redirecionados a um novo grupo após a troca de vínculo. O grupo deve ser administrado pelo cliente e conter somente pessoas autorizadas a ver as imagens.

`integrations/outbox.py` guarda cada envio em `state/telegram-outbox.sqlite3` antes da chamada à API. A chave `case_id:tipo` impede que a mesma intenção seja enfileirada duas vezes. Erros temporários recebem novas tentativas com espera progressiva; respostas definitivas, como HTTP 400/403, ficam em estado `failed`. Após reinício, envios pendentes são retomados e evidências interrompidas são remontadas a partir dos segmentos originais preservados. O estado da fila aparece em `runtime_status.json`, em `pilot_cases.telegram_deliveries`. A entrega é **pelo menos uma vez**: se o Telegram aceitar uma mensagem e a resposta se perder, uma tentativa posterior pode gerar duplicata. O identificador do caso permite reconhecê-la.

Com o Telegram habilitado, `capture/health.py` observa cada câmera ativa. Se ela permanecer sem quadros por `pilot.camera_offline_alert_seconds` (padrão: 30 s), enfileira um aviso de indisponibilidade; quando os quadros retornam, enfileira um aviso de recuperação. Uma queda curta não gera mensagem. O estado da queda fica em `state/camera_health.json`, para evitar repetir avisos após reiniciar o núcleo. A recuperação aguarda o envio do aviso de queda na fila. O estado por câmera aparece em `runtime_status.json`, em `capture_states` e `camera_outages`. Sem Telegram configurado, o monitoramento continua, mas não são enviados avisos externos.

Fontes RTSP/RTMP rodam em `capture/worker.py`, num processo isolado por câmera. O núcleo recebe quadros JPEG pelo pipe com o horário de captura e aceita até 30 quadros por segundo, respeitando o que a câmera entrega. Se o leitor parar de responder, apenas ele é encerrado e inicia-se a reconexão progressiva. A conversão para JPEG ainda acrescenta perda de compressão e custo de CPU; medir qualidade e capacidade com as câmeras reais do piloto. Perda de uma câmera de saída não é interpretada como saída de pessoa. A captura mantém uma fila limitada a 60 quadros compactados por câmera, que o núcleo esvazia em ordem para alimentar os gravadores; a inferência continua usando somente o quadro mais recente. Se o processamento ficar atrasado por mais tempo do que a fila suporta, quadros são descartados com aviso no log e contador `recording_frames_dropped` no estado da câmera. O gravador usa a cadência observada dos quadros para reproduzir trechos regulares na velocidade certa. Quadros perdidos geram um corte e um intervalo documentado, sem interpolação ou congelamento artificial.

O launcher reinicia o núcleo quando ele encerra inesperadamente, até cinco vezes em cinco minutos. Os logs removem URLs de rede e credenciais; testes de conexão enviam os dados por POST, e a prévia usa ID da câmera ou autorização temporária. `config/config.yaml` é local e ignorado pelo Git; se ele não existir, o programa o cria a partir de `config/config.template.yaml` sem substituir configurações salvas. O YAML local ainda contém credenciais em texto simples, então seu acesso no sistema operacional deve ser restrito.

Para o piloto, cadastre câmeras com áreas **Produtos**, **Caixa** e **Saída** que cubram os pontos relevantes. A associação entre câmeras e as hipóteses de interação ainda precisam ser medidas com vídeos reais, incluindo pessoas parecidas, oclusões, múltiplas pessoas, produtos pequenos e perda de conexão. A implementação atual é uma base testável de regras e evidência, não um detector validado de furto.

## Limites importantes do Alpha

O Alpha reconhece classes genéricas do modelo COCO, mas não conclui sozinho que houve furto, identifica marcas/SKUs ou substitui uma análise humana. Latas e mercadorias específicas exigem um modelo treinado para o ambiente do cliente. A inferência é local, as credenciais das câmeras ficam no YAML em texto simples, e processamento em nuvem, autenticação de usuários, instalador Windows e execução como serviço ainda não fazem parte desta versão.

Antes de distribuir uma versão comercial proprietária, decidir o licenciamento do Ultralytics e dos pesos usados. O fornecedor informa que o uso sob AGPL-3.0 exige cumprir suas obrigações de código aberto; a alternativa para produto proprietário é a licença Enterprise: https://www.ultralytics.com/license.

O modelo de reidentificação foi baixado da origem oficial do Open Model Zoo e testado com OpenVINO. Os hashes dos arquivos recebidos não coincidem com os publicados no manifesto, apesar de uma segunda transferência idêntica. Veja `models/README.md`. Essa divergência e a procedência/licença dos pesos precisam ser resolvidas antes da distribuição comercial. O pacote Alpha de teste inclui o aviso de licença do Open Model Zoo.

## Arquitetura

| Componente | Responsabilidade |
| --- | --- |
| `app.py` | Processo de monitoramento, captura, inferência, eventos, gravação e atualização de `runtime_status.json`. |
| `setup_server.py` | Painel HTTP local em `http://127.0.0.1:8765` para configurar as fontes. |
| `capture/capture.py`, `capture/worker.py` | Captura local ou processo isolado para fonte de rede, watchdog e reconexão. |
| `capture/health.py` | Estado persistente de quedas e recuperações de câmeras. |
| `detector/detector.py` | Carregamento do modelo, filtro de classes e detecção/rastreamento. |
| `events/engine.py` | Filtro por perfil da câmera, áreas nomeadas e cooldown entre eventos. |
| `recording/recorder.py` | Buffers circular, vídeo original, vídeo analisado e JSON do evento. |
| `ui/renderer.py` | Renderização da grade, caixas coloridas, classes e confiança das detecções. |
| `ui/configurator_ui.js`, `ui/configurator_ui.css` | Navegação, etapas do cadastro e layout responsivo do configurador. |
| `integrations/` | Integrações externas para avisos e entrega de evidências. |
| `launcher.py` | Orquestração do pacote executável: inicia o núcleo, o configurador e abre o navegador. |
| `config/config.yaml` | Configuração persistida das câmeras e parâmetros do sistema. |
| `config/config.template.yaml` | Configuração inicial vazia usada para criar cada pacote de cliente. |
| `docs/cliente/` | Manual do usuário e notas de versão distribuídos dentro do ZIP. |
| `models/` | Peso YOLO de detecção e modelo OpenVINO de reidentificação usados pelo monitoramento, com avisos de licença. |

## Requisitos de desenvolvimento

- Windows 10/11 para o pacote atual; a captura de fontes de rede usa OpenCV e FFmpeg.
- Python 3.10 ou superior; o ambiente usado para o Alpha é Python 3.13.
- Uma URL RTSP, uma URL de leitura RTMP/RTMPS ou uma câmera que permita publicar RTMP para testar.
- O arquivo `models/yolov8n.pt`, ou outro modelo compatível configurado em `detector.model_path`.
- CPU funciona para testes. Uma GPU compatível com PyTorch melhora o desempenho quando há várias câmeras.

## Instalação para desenvolver

No PowerShell, na raiz do projeto:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Se a política do PowerShell impedir a ativação, execute os comandos usando diretamente `venv\Scripts\python.exe`.

## Executar a versão fonte

Para iniciar núcleo e configurador no mesmo terminal, execute na raiz do projeto:

```powershell
.\scripts\run-dev.ps1
```

O terminal identifica as linhas como `[CORE]` e `[CONFIG]`. Em desenvolvimento, não são criados arquivos de log; pressione `Ctrl+C` para encerrar os dois processos. Se a execução de scripts PowerShell estiver bloqueada, use `venv\Scripts\python.exe scripts\run_dev.py`.

Também é possível iniciar manualmente em dois terminais com o ambiente virtual ativo:

```powershell
python app.py
```

```powershell
python setup_server.py
```

Depois abra `http://127.0.0.1:8765`. O painel precisa estar ativo para configurar fontes; o monitoramento continua no `app.py`. Para encerrar, volte aos terminais e pressione `Ctrl+C`.

Também existe o `launcher.py`, que inicia os dois processos quando os executáveis internos do pacote estão presentes. Rodar `python launcher.py` diretamente só é útil durante a preparação do pacote; para uso do cliente, utilize o executável empacotado descrito abaixo.

## RTMP para desenvolvimento

O painel pode receber a publicação de uma câmera RTMP por meio do MediaMTX integrado ao pacote Windows. Para desenvolvimento local, execute `.\venv\Scripts\python.exe scripts\fetch_mediamtx.py` uma vez; o build de release baixa, verifica e inclui o receptor automaticamente. O VIGIL.AI também lê URLs RTMP/RTMPS de servidores externos. O fluxo e os limites de rede estão em [docs/desenvolvimento/RTMP.md](docs/desenvolvimento/RTMP.md).

## Executar o pacote Alpha

O artefato desta entrega é `VigilAI-alpha-0.3.2.zip`. Extraia o ZIP em uma pasta com permissão de escrita e execute o `.exe` de mesmo nome. O launcher inicia o núcleo e o configurador, abre o navegador local e encerra o configurador quando o núcleo termina.

A pasta extraída precisa permanecer inteira: o executável depende de `core/`, `configurator/`, `config/`, do modelo e dos arquivos de runtime. O YAML e os clipes ficam na pasta do pacote, para que a instalação seja portátil e possa ser copiada para outro computador.

A instalação inicia sem câmeras. O cadastro salvo fica em `config/config.yaml` dentro da pasta da instalação. Ao fechar e abrir novamente o VIGIL.AI, o núcleo recarrega esse arquivo e restaura as mesmas fontes, zonas, detecções e tempos.

## Fluxo do painel

O topo oferece navegação visível para **Câmeras cadastradas**, **Adicionar câmera**, **Ocorrências** e **Telegram**. Em **Adicionar câmera**, o cadastro segue três etapas:

1. **Fonte:** informe o nome, escolha RTSP, envio RTMP ou leitura RTMP/RTMPS e preencha os campos exibidos. Para RTSP e leitura RTMP, use **Testar conexão**. Para envio RTMP, gere o endereço e aguarde vídeo da câmera. O estado da conexão aparece junto ao botão.
2. **Áreas:** após confirmar vídeo, configure detecções e áreas. Em telas largas, a prévia fica ao lado do editor; em telas pequenas, aparece acima dele.
3. **Revisão:** confira nome, tipo de fonte, áreas e tempos do clipe; então use **Salvar configuração**. O cadastro passa a aparecer em **Câmeras cadastradas**, onde o cartão abre a edição.

Ao mudar o tipo de fonte, a seleção anterior, a prévia, a zona e o estado do teste são limpos. Uma fonte já vinculada não pode ser testada ou cadastrada novamente; primeiro exclua o cadastro que a utiliza. Durante a edição, a fonte vinculada é mostrada em modo somente leitura. Isso vale para câmera IP, RTMP/RTMPS e NVR/canal.

### Tipos de fonte

**Câmera de rede (RTSP)** — informe host/IP, credenciais, fabricante, canal, stream, protocolo e porta. O campo de caminho RTSP é preenchido pelo sistema a partir desses dados e fica somente leitura.

**Stream RTMP/RTMPS** — informe a URL completa de **leitura** do stream no servidor RTMP. A câmera que publica RTMP precisa apontar para esse servidor, e o vídeo precisa estar ativo antes do teste de conexão. Consulte o roteiro de ingestão acima.

**Câmera que envia RTMP** — informe um nome, confirme o endereço do computador na rede e gere a URL exclusiva. Configure essa URL como destino no aplicativo da câmera. O painel aguarda um quadro real antes de liberar prévia e salvamento. O canal permanece vinculado ao cadastro e é restaurado no reinício. Para usar a internet, ainda é necessário configurar roteamento e transporte protegido.

Para um NVR com várias câmeras, cada canal que será monitorado deve ter um cadastro próprio (por exemplo, `NVR Entrada`, `NVR Caixa` e `NVR Estoque`). Isso permite áreas, classes e um estado independente por canal. Canais sem cadastro não entram no processamento.

## Zona, eventos e clipes

Cada área é armazenada como `[x1, y1, x2, y2]`, com todos os valores entre `0` e `1`, dentro da lista `camera.zones`. `0,0` é o canto superior esquerdo e `1,1` é o canto inferior direito. O painel converte o desenho para essa escala, então as áreas continuam válidas mesmo quando a resolução muda.

Quando o centro da caixa de uma detecção selecionada entra em uma área, o motor cria um evento como `person_in_restricted_zone` ou `handbag_in_restricted_zone`. Ao mudar de uma área nomeada para outra, o mesmo objeto rastreado gera uma nova entrada na linha do tempo, mesmo quando as áreas encostam. O JSON inclui classe, ID local rastreado, confiança, `camera_id`, `zone_id`, `zone_name`, `zone_type` e a linha do tempo do clipe. O cooldown evita repetir a entrada na mesma área continuamente. O gravador mantém os últimos `recording.before_seconds` de vídeo e continua por `recording.after_seconds` após cada transição, até `recording.max_event_seconds`.

Por padrão, os arquivos são gravados em `events/clips/<camera>/`:

- `incidents/event_YYYYMMDD_HHMMSS_microssegundos/original.mp4`: clipe original.
- `incidents/event_YYYYMMDD_HHMMSS_microssegundos/evento.json`: metadados e linha do tempo do incidente.
- `<nome-da-area>/area.json`: metadados de cada área configurada.
- `<nome-da-area>/event_....json`: referência pesquisável para cada incidente que tocou a área.

Um incidente que passa por várias áreas mantém um único vídeo original H.264. Os eventos e as áreas permanecem nos metadados, mas as caixas de cada quadro não são persistidas; ainda não é possível reconstruir fielmente o antigo vídeo de análise. Cada área configurada recebe uma pasta diretamente dentro da câmera, com o nome usado no painel. Se houver nomes repetidos, o ID é acrescentado apenas nesses casos. Essas pastas armazenam referências JSON para consulta, sem duplicar arquivos de vídeo.

## Configuração YAML

Um exemplo mínimo:

```yaml
capture:
  connection:
    network_open_timeout_seconds: 8
    network_read_timeout_seconds: 5
    frame_stall_timeout_seconds: 5
    reconnect_initial_seconds: 2
    reconnect_max_seconds: 30
    reconnect_stable_seconds: 60
  cameras:
    - id: entrada
      name: Entrada
      source: rtsp://192.168.1.50:554/Streaming/Channels/101
      zone: [0.10, 0.10, 0.82, 0.82]
      zones:
        - id: produtos
          name: Produtos
          type: products
          coordinates: [0.10, 0.10, 0.82, 0.82]
      detection:
        classes: [person, backpack, handbag, suitcase]
      enabled: true

detector:
  model_path: models/yolov8n.pt
  confidence: 0.5
  classes: [person, car, dog, cat, bird, backpack, handbag, suitcase, bottle, cup, laptop, cell phone]

performance:
  inference_fps: 5
  display_fps: 20
  display_size: [640, 360]
  camera_timeout_seconds: 5

events:
  cooldown_seconds: 10

recording:
  output_dir: events/clips
  fps: 20
  before_seconds: 10
  after_seconds: 5
  max_event_seconds: 60
```

Prefira alterar o YAML pelo painel. A lista `detector.classes` define as classes analisadas; use os nomes do modelo COCO em inglês ou deixe a lista vazia para analisar todas as classes disponíveis. Se for necessário editar manualmente, mantenha `source`, `id`, `zone` e `enabled` válidos. O `app.py` recarrega o arquivo quando seu conteúdo muda e atualiza as câmeras e classes em runtime.

`capture.connection` é uma configuração avançada do sistema. Para fontes de rede, o VIGIL.AI limita a abertura do stream, a espera por quadro e as tentativas de reconexão. Quando uma câmera cai, as tentativas seguem um backoff de `reconnect_initial_seconds` até `reconnect_max_seconds`; após `reconnect_stable_seconds` de vídeo estável, a próxima falha volta ao intervalo inicial.

## Estado e diagnóstico

`runtime_status.json` é escrito pelo monitoramento para indicar câmeras ativas, erros, estado da conexão e última atualização. Ele é um artefato local e não deve ser versionado. Uma tela preta com `Câmera/NVR sendo utilizada` significa que a fonte está ocupada pelo `app.py`; `OFFLINE` significa que a fonte não respondeu. O painel informa quando a câmera está conectando, reconectando ou sem entregar quadros.

Mensagens comuns:

- **Porta 8765 ocupada:** encerre outro `setup_server.py` ou altere a porta no código antes de iniciar.
- **Fonte já vinculada:** edite o cadastro existente ou exclua-o antes de reutilizar o dispositivo.
- **Fonte não suportada:** cadastros antigos de webcam continuam visíveis para exclusão, mas não entram no monitoramento; use uma câmera RTSP ou RTMP.
- **Modelo não encontrado:** confira `detector.model_path` e mantenha o `.pt` na pasta `models` do pacote.
- **RTSP/RTMP offline:** valide IP, porta, credenciais, rede e se o stream está realmente publicado no servidor de origem.
- **Desempenho baixo:** reduza `display_size` e `inference_fps`, use o stream secundário e evite abrir uma janela de vídeo por processo.


### Diagnóstico de fontes

O teste de uma fonte captura as falhas do OpenCV sem encerrar o configurador. A resposta informa um código técnico, como `SOURCE_OPEN_FAILED`. O log do teste usa somente nome da câmera, operação, tipo e código; durante o monitoramento, o leitor isolado transmite o código da falha ao núcleo, que registra nome, código, tentativa e espera para reconexão. O stderr bruto desse leitor é descartado, evitando duplicação e vazamento de dados da fonte. Em desenvolvimento, as mensagens aparecem somente no terminal. No pacote portátil, os arquivos ficam em `core/logs/`: `core-AAAA-MM-DD-NNN.log` registra processamento e eventos/casos; `configurator-AAAA-MM-DD-NNN.log` registra o painel e revisões; `mediamtx-AAAA-MM-DD-NNN.log` registra o receptor RTMP. `core-stdio-*` e `configurator-stdio-*` guardam stdout/stderr dos processos, inclusive avisos de bibliotecas nativas do processo principal. Cada família abre um novo arquivo ao mudar o dia ou atingir 10 MiB; arquivos com mais de 14 dias são removidos, e cada família fica abaixo de aproximadamente 50 MiB (250 MiB para as cinco famílias). Sob muitas falhas, o limite de espaço pode eliminar logs antes de 14 dias. `launcher_error.log` guarda apenas o erro mais recente do iniciador. Dados e vídeos de ocorrências têm retenção separada.

## Verificações antes de um commit

```powershell
python -m unittest discover -s tests -v
python -m py_compile app.py setup_server.py launcher.py capture\capture.py capture\worker.py capture\health.py capture\redaction.py tracking\reid.py tracking\visits.py events\interactions.py events\visit_rules.py events\exit_watcher.py recording\continuous.py recording\cases.py recording\review.py integrations\outbox.py integrations\telegram.py
git status --short
```

Não inclua ambiente virtual, clipes, estados de execução, caches, builds ou credenciais no commit. O `.gitignore` do projeto já cobre esses artefatos. Se um cliente fornecer uma configuração real, remova usuários, senhas, IPs públicos e URLs privadas antes de compartilhá-la.

## Build para distribuição

O build depende do PyInstaller e das dependências instaladas no ambiente virtual. Os arquivos `.spec`, `build/`, `dist/` e `.release-work/` são saídas locais e estão ignorados no Git. Gere uma build somente quando houver uma versão para entregar:

**Licenciamento do codificador:** `imageio-ffmpeg` inclui um executável FFmpeg com `--enable-gpl --enable-version3` e `libx264`. A licença BSD do wrapper Python não cobre esse executável. Antes de distribuir comercialmente um pacote com ele, verifique os avisos, licenças e disponibilização do código-fonte correspondente conforme as [orientações do FFmpeg](https://ffmpeg.org/legal.html). Esta alteração ainda não foi validada em uma build comercial. Consulte [CODIFICADOR-H264.md](docs/desenvolvimento/CODIFICADOR-H264.md).

```powershell
.\scripts\build-release.ps1 --name alpha-0.3.2
```

`--name` é obrigatório e recebe o identificador da versão. Por exemplo, `--name alpha-0.3.2` gera `dist/VigilAI-alpha-0.3.2.zip`, contendo o launcher `VigilAI-alpha-0.3.2.exe`. Se o parâmetro for omitido, o script encerra sem iniciar a build.

Cada build copia `config/config.template.yaml` para o pacote. Assim, o cliente sempre recebe uma instalação zerada, mesmo que o desenvolvedor tenha câmeras cadastradas no `config/config.yaml` local.

O script mostra uma barra de progresso por etapas: geração do launcher, configurador, núcleo, cópia dos arquivos e compactação. O percentual é uma estimativa baseada nas fases informadas pelo PyInstaller; ele serve para acompanhar o andamento, enquanto o processo continua podendo demorar por causa do PyTorch, torchvision, OpenCV, YOLO e do modelo incluído.

Valide o ZIP em uma máquina limpa antes de enviá-lo ao sócio ou a um cliente. O manual `docs/cliente/LEIA-ME.txt` e as notas da atualização `docs/cliente/NOTAS-DA-VERSAO.txt` são incluídos na raiz do pacote. A build atualiza a versão exibida nos dois documentos de acordo com o valor informado em `--name`.

Antes de gerar uma nova entrega, atualize `docs/cliente/NOTAS-DA-VERSAO.txt` com as mudanças, correções e limitações daquela versão. Esse arquivo é voltado ao cliente; não inclua detalhes internos, senhas, URLs ou informações de desenvolvimento.

## Próximos passos fora do Alpha

Inferência em serviço/cloud, autenticação, criptografia de credenciais, atualização automática, execução como serviço do Windows, suporte robusto a múltiplos canais de NVR e validação das regras com vídeos reais devem ser planejados antes de uma versão Beta comercial.
