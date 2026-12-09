# VIGIL.AI — Alpha 0.4.1

VIGIL.AI é um protótipo de vigilância inteligente para executar localmente, receber vídeo de câmeras, detectar pessoas e objetos configurados em áreas nomeadas e salvar clipes de eventos com metadados de análise. O primeiro piloto tem como público o minimercado autônomo, sem atendente: o responsável acompanha possíveis perdas enquanto o cliente se atende no totem. Esta documentação descreve o estado da versão Alpha para desenvolvedores e para quem precisa preparar uma instalação de teste.

O [escopo do primeiro piloto](docs/negocio/ESCOPO-PILOTO.md) registra o foco em minimercados autônomos e a nomenclatura atual. As [regras de negócio da Alpha 0.3.2](docs/negocio/REGRAS-DE-NEGOCIO-ALPHA-0.3.2.md) permanecem como referência histórica anterior a essa decisão.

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
- **Áreas monitoradas**, com nome e tipo (Área de interesse, Produtos, Totem, Entrada ou Saída). A área é desenhada sobre a prévia e armazenada em coordenadas normalizadas. O tipo técnico `checkout` permanece para ler cadastros anteriores.

O núcleo executa uma inferência com a união das classes usadas pelas câmeras e filtra os eventos de entrada em áreas conforme o perfil de cada uma. As classes necessárias às regras do piloto (pessoa, volumes pessoais e `pilot.product_classes`) também entram na inferência. Cada câmera possui seu próprio rastreador local, reiniciado se a fonte reconectar. Os eventos informam `camera_id`, `zone_id`, `zone_name`, `track_id` local e, quando possível, um `visit_id` temporário.

## Piloto de ocorrências entre câmeras

O modelo OpenVINO `person-reidentification-retail-0287` extrai uma descrição visual da pessoa. `tracking/visits.py` combina essa descrição com tempo e presença simultânea para associar rastros locais de câmeras diferentes a uma visita temporária. Empates e associações fracas permanecem separados e são marcados como incertos. O ID não identifica civilmente uma pessoa e pode errar quando roupa, luz ou ângulo mudam.

`events/interactions.py` observa objetos genéricos que o YOLO consegue detectar em uma área do tipo **Produtos**: garrafa, copo, notebook e celular. Movimento após proximidade de uma pessoa gera uma hipótese de retirada; proximidade estável de outra pessoa gera hipótese de transferência; objeto visível sem pessoa pode indicar devolução ou item deixado para trás. O desaparecimento de um objeto perto de uma bolsa gera hipótese de ocultação. Essas regras não reconhecem latas, SKUs, produtos pequenos, pagamento ou ocultação em roupas.

`events/hand_in_bag.py` cobre o maior risco da seção 10: como o detector genérico não vê a maioria dos produtos, a regra olha o **gesto**. O modelo de pose (`detector/pose.py`, `yolov8n-pose`) encontra as pessoas e os pontos do corpo; quando um punho fica dentro da caixa de uma mochila, bolsa ou mala próxima à pessoa em pelo menos 2 análises dentro de 10 segundos, e a pessoa passou pela área **Produtos** no último minuto, nasce o fato `hand_in_bag`. Em `events/visit_rules.py` ele vira um "item não identificado" da visita: sem passagem pelo Totem o caso é **Revisar** (`totem_nao_observado` + `mao_na_bolsa`); com passagem pelo Totem depois do gesto, **Atenção** (`mao_na_bolsa`); e o gesto feito depois de tempo suficiente no Totem é tratado como guardar as compras e não abre caso. Num conjunto público de vídeos encenados (MNNIT, 182 vídeos, licença CC BY 4.0), esse critério marcou 58% dos furtos e 12% dos vídeos normais; o detector genérico sozinho ficou no nível do acaso. É um indício para revisão, não prova.

Com a regra ligada (`pilot.hand_in_bag.enabled`, padrão `true`), as pessoas vêm do pose a cada análise e o detector de objetos roda a `object_detection_fps` (padrão 2,5 por segundo), reaproveitando as últimas caixas de objetos entre uma execução e outra. Mochila, bolsa e mala são aceitas a partir de `bag_confidence` (0,35), abaixo da confiança geral, porque com 0,5 o sinal caía para 36% dos furtos; essas detecções extras alimentam só esta regra (`Detector.visible` as remove das demais). Sem o modelo de pose, o núcleo registra o motivo no log e volta ao detector sozinho. `scripts/testar_mao_na_bolsa.py` roda a regra em vídeos pelo mesmo código do núcleo, para conferir cenas encenadas (ver "Teste da regra em vídeos" no PILOTO.md).

`events/visit_rules.py` acumula o tempo observado na área **Totem** por item, reiniciando a contagem para um novo item. Quando a pessoa deixa a área **Saída** e não reaparece por 3 segundos, o motor pode abrir um caso se o item ainda estiver associado a ela e não houver passagem observada no totem, o tempo observado for menor que `pilot.minimum_checkout_seconds` ou houver hipótese de ocultação. Um caso é sempre **possível ocorrência para revisão**, nunca confirmação de furto. A câmera de saída precisa continuar conectada; o desaparecimento da imagem não prova que a pessoa cruzou a porta. O sistema ainda não recebe transações do totem.

`recording/continuous.py` mantém um buffer temporário por câmera na resolução recebida e com até 30 fps efetivos, em segmentos H.264 de até 10 segundos e por até 15 minutos (`pilot.segment_seconds`, `retention_seconds`). `recording/video_writer.py` usa o FFmpeg do pacote `imageio-ffmpeg` com x264 CRF 20 e preset `veryfast`; a captura ainda passa por JPEG antes da gravação, portanto há recompressão e possível perda de detalhes. O vídeo final usa a cadência observada, limitada a 30 fps, e a resolução recebida; não amplia artificialmente a imagem. Quando a saída abre um caso, `recording/cases.py` cria **um clipe centrado no instante da saída observada**. A duração padrão solicitada é 30 segundos: 15 antes e 15 depois. O configurador permite ajustar a duração total de 2 a 60 segundos por câmera. A metade posterior é aguardada sem bloquear o monitoramento, e o caso pendente é persistido para sobreviver a reinícios. O sistema preserva apenas os segmentos necessários ao clipe. Se faltar imagem, o intervalo indisponível fica registrado em `caso.json` (`evidence_gaps`). O caso fica em `events/clips/cases/C-.../` com `caso.json`, `originais/` e `evidencia.mp4`. Este clipe **não é a visita completa**.

No pacote Windows, esse diretório fica dentro de `core/events/clips`; em desenvolvimento, fica em `events/clips` na raiz do projeto. Clipes comuns, segmentos temporários e casos usam a mesma raiz absoluta definida por `recording.output_dir`.

O painel tem **Revisar ocorrências** em `/cases`: mostra indícios, estado do vídeo, download do clipe, exportação completa sob demanda, preservação e exclusão manual. A classificação humana agora oferece **Não pago**, **Pago**, **Alarme falso** e **Inconclusivo**; os valores antigos continuam legíveis. `revisao.json` guarda o estado atual e um histórico de cada classificação ou correção, com horário e origem. O painel local ainda não tem contas de usuário, portanto registra a origem como painel, sem identidade pessoal. As novas gravações usam retenção de 7 dias para clipes comuns e 30 dias para ocorrências. Alarmes falsos vencem em até 7 dias após a revisão, limitados a 30 dias do evento. A preservação manual estende o prazo para até 90 dias do evento. Veja [Seção 8](docs/negocio/SECAO-8-RETENCAO.md) para migração do acervo e limpeza das filas. A exportação ZIP contém `evidencia.mp4`, segmentos originais do caso, JSONs, `RESUMO.txt` e `manifesto.json` com SHA-256. Os hashes verificam alterações posteriores à exportação e não autenticam a origem do vídeo.

O envio ao Telegram é opcional. Há dois modos. **Bot compartilhado:** configure `VIGILAI_HUB_URL`, `VIGILAI_HUB_INSTALLATION_ID` e `VIGILAI_HUB_INSTALLATION_KEY` (em desenvolvimento, no ambiente do `run-dev`; na versão instalada, em `config\vigilai.env` da pasta de dados) e execute uma instância separada de `integrations/telegram_hub.py` com o token do bot. Na aba Telegram, salve o nome da loja e use o link exclusivo para adicionar o bot ao grupo privado. O vínculo é automático; cada loja tem seu grupo, mas o token fica somente no hub. Um administrador designa o responsável respondendo a uma mensagem dele com `/revisor@NomeDoBot`. O hub registra quem respondeu. Consulte [TELEGRAM-HUB.md](docs/desenvolvimento/TELEGRAM-HUB.md) para provisionamento, limites e implantação. O serviço central ainda não está hospedado ou incluído no instalador.

**Modo legado, um bot por instalação:** sem `VIGILAI_HUB_URL`, crie um bot com o BotFather e forneça `VIGILAI_TELEGRAM_BOT_TOKEN` a ambos os processos. No painel, gere um código, adicione o bot ao grupo e peça ao responsável que envie `/vincular@NomeDoBot CODIGO`; **Verificar grupo** vincula o destino e a conta responsável. O mesmo token não pode ser compartilhado entre instalações desse modo, pois os consumidores de `getUpdates` disputariam mensagens. Nos dois modos, o número de telefone não é um destino da API e o nome da loja continua na aba Telegram, somente para leitura após salvar até usar **Corrigir nome**.

Para casos com notificação habilitada, o sistema manda um aviso ao abrir o caso e, após gravar a metade posterior, envia **o clipe da ocorrência**, se tiver até 8 MB. Acima desse teto interno, envia orientação para consultar o arquivo no painel local. As mensagens não incluem identificação civil nem afirmam que houve furto. Alertas antigos da fila não são redirecionados a um novo grupo após a troca de vínculo. O grupo deve ser administrado pelo cliente e conter somente pessoas autorizadas a ver as imagens.

Na parte visual da Seção 4, casos de **Revisar** notificam o Telegram e casos de **Atenção** ficam no painel por padrão; a aba Telegram permite também enviar Atenção e definir um horário silencioso para casos. Todos os casos gerados continuam com clipe local. `pilot.exit_absence_seconds` (padrão 3 s) e `pilot.minimum_checkout_seconds` (padrão 15 s) são parâmetros técnicos do YAML. As regras e as partes em espera por dados de venda estão em [SECAO-4-AUTOATENDIMENTO.md](docs/negocio/SECAO-4-AUTOATENDIMENTO.md). A preferência de Atenção e o silêncio não afetam avisos técnicos de câmera offline.

`integrations/outbox.py` guarda cada envio em `state/telegram-outbox.sqlite3` (legado) ou `state/telegram-hub-outbox.sqlite3` (hub) antes da chamada à API. A chave `case_id:tipo` impede que a mesma intenção seja enfileirada duas vezes. Erros temporários recebem novas tentativas com espera progressiva; respostas definitivas, como HTTP 400/403, ficam em estado `failed`. Após reinício, envios pendentes são retomados e evidências interrompidas são remontadas a partir dos segmentos originais preservados. O estado da fila aparece em `runtime_status.json`, em `pilot_cases.telegram_deliveries`. A entrega é **pelo menos uma vez**: se o Telegram aceitar uma mensagem e a resposta se perder, uma tentativa posterior pode gerar duplicata. O identificador do caso permite reconhecê-la.

Com o Telegram habilitado, `capture/health.py` observa cada câmera ativa. Se ela permanecer sem quadros por `pilot.camera_offline_alert_seconds` (padrão: 30 s), enfileira um aviso de indisponibilidade; quando os quadros retornam, enfileira um aviso de recuperação. Uma queda curta não gera mensagem. O estado da queda fica em `state/camera_health.json`, para evitar repetir avisos após reiniciar o núcleo. A recuperação aguarda o envio do aviso de queda na fila. O estado por câmera aparece em `runtime_status.json`, em `capture_states` e `camera_outages`. Sem Telegram configurado, o monitoramento continua, mas não são enviados avisos externos.

Fontes RTSP/RTMP rodam em `capture/worker.py`, num processo isolado por câmera. O núcleo recebe quadros JPEG pelo pipe com o horário de captura e aceita até 30 quadros por segundo, respeitando o que a câmera entrega. Se o leitor parar de responder, apenas ele é encerrado e inicia-se a reconexão progressiva. A conversão para JPEG ainda acrescenta perda de compressão e custo de CPU; medir qualidade e capacidade com as câmeras reais do piloto. Perda de uma câmera de saída não é interpretada como saída de pessoa. A captura mantém uma fila limitada a 60 quadros compactados por câmera, que o núcleo esvazia em ordem para alimentar os gravadores; a inferência continua usando somente o quadro mais recente. Se o processamento ficar atrasado por mais tempo do que a fila suporta, quadros são descartados com aviso no log e contador `recording_frames_dropped` no estado da câmera. O gravador usa a cadência observada dos quadros para reproduzir trechos regulares na velocidade certa. Quadros perdidos geram um corte e um intervalo documentado, sem interpolação ou congelamento artificial.

Na versão instalada, o Windows reinicia o núcleo e o painel quando eles encerram inesperadamente. Os logs do programa removem URLs de rede e credenciais. A saída bruta dos processos, gravada em `logs\services` pelos serviços, não passa por esse filtro e pode conter mensagens nativas do OpenCV/FFmpeg com endereços de câmera; ela fica na pasta de dados restrita a administradores e não deve ser compartilhada sem revisão. Testes de conexão enviam os dados por POST, e a prévia usa ID da câmera ou autorização temporária. `config/config.yaml` é local e ignorado pelo Git; se ele não existir, o programa o cria a partir de `config/config.template.yaml` sem substituir configurações salvas. O YAML local ainda contém credenciais em texto simples, então seu acesso no sistema operacional deve ser restrito.

Para o piloto, cadastre câmeras com áreas **Produtos**, **Totem** e **Saída** que cubram os pontos relevantes. A associação entre câmeras e as hipóteses de interação ainda precisam ser medidas com vídeos reais, incluindo pessoas parecidas, oclusões, múltiplas pessoas, produtos pequenos e perda de conexão. A implementação atual é uma base testável de regras e evidência, não um detector validado de furto.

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
| `runtime_paths.py` | Resolve a pasta de dados (desenvolvimento ou instalada) e carrega `config/vigilai.env`. |
| `installer/vigilai.iss` | Script do Inno Setup: instalação, serviços do Windows, pasta de dados e desinstalação. |
| `config/config.yaml` | Configuração persistida das câmeras e parâmetros do sistema. |
| `config/config.template.yaml` | Configuração inicial vazia usada para criar cada pacote de cliente. |
| `docs/cliente/` | Manual do usuário e notas de versão distribuídos com o instalador. |
| `models/` | Pesos YOLO de detecção e de pose e modelo OpenVINO de reidentificação usados pelo monitoramento, com avisos de licença. |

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

O terminal identifica as linhas como `[CORE]` e `[CONFIG]`. Em desenvolvimento, não são criados arquivos de log, exceto as métricas do piloto em `logs/metricas/`, ignorada pelo Git; pressione `Ctrl+C` para encerrar os dois processos. Se a execução de scripts PowerShell estiver bloqueada, use `venv\Scripts\python.exe scripts\run_dev.py`.

Também é possível iniciar manualmente em dois terminais com o ambiente virtual ativo:

```powershell
python app.py
```

```powershell
python setup_server.py
```

Depois abra `http://127.0.0.1:8765`. O painel precisa estar ativo para configurar fontes; o monitoramento continua no `app.py`. Para encerrar, volte aos terminais e pressione `Ctrl+C`.

Na versão instalada, os dois processos rodam como serviços do Windows, sem launcher.

## RTMP para desenvolvimento

O painel pode receber a publicação de uma câmera RTMP por meio do MediaMTX integrado ao pacote Windows. Para desenvolvimento local, execute `.\venv\Scripts\python.exe scripts\fetch_mediamtx.py` uma vez; o build de release baixa, verifica e inclui o receptor automaticamente. O VIGIL.AI também lê URLs RTMP/RTMPS de servidores externos. O fluxo e os limites de rede estão em [docs/desenvolvimento/RTMP.md](docs/desenvolvimento/RTMP.md).

## Executar o pacote

A entrega é o instalador `VigilAI-<versão>-Setup.exe`. Ele instala o programa em `C:\Program Files\VIGIL.AI` e pede uma pasta de dados, por padrão `C:\ProgramData\VIGIL.AI`, onde ficam a configuração, as gravações, as filas de envio e os logs. O núcleo (`VigilAICore`) e o painel (`VigilAIConfig`) passam a ser serviços do Windows. Eles iniciam com o computador, sem login, e o Windows os reinicia em caso de falha. O painel continua em `http://127.0.0.1:8765`, com atalho no menu Iniciar. Uma nova versão é instalada por cima e preserva a pasta de dados. A desinstalação pelo Painel de Controle pergunta se os dados devem ser mantidos. Detalhes, parâmetros e roteiro de validação estão em [docs/desenvolvimento/INSTALADOR.md](docs/desenvolvimento/INSTALADOR.md).

As versões até a Alpha 0.3.3 eram distribuídas em um ZIP portátil, com launcher. Esse formato foi descontinuado. Para migrar um equipamento, veja a seção de limitações do guia do instalador.

A instalação inicia sem câmeras. O cadastro salvo fica em `config/config.yaml` dentro da pasta de dados. Ao reiniciar, o núcleo recarrega esse arquivo e restaura as mesmas fontes, zonas, detecções e tempos. Em desenvolvimento, a pasta de dados é a raiz do projeto. A variável `VIGILAI_DATA_DIR` aponta outra pasta, por exemplo para testes.

Serviços do Windows não enxergam as variáveis de ambiente do usuário. Na versão instalada, as credenciais do hub (`VIGILAI_HUB_*`) ou o token do modo anterior (`VIGILAI_TELEGRAM_BOT_TOKEN`) ficam em `config\vigilai.env` dentro da pasta de dados. Esse arquivo é criado pelo instalador com os nomes comentados.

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

Para um NVR com várias câmeras, cada canal que será monitorado deve ter um cadastro próprio (por exemplo, `NVR Entrada`, `NVR Totem` e `NVR Estoque`). Isso permite áreas, classes e um estado independente por canal. Canais sem cadastro não entram no processamento.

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
  idle_inference_fps: 1
  idle_after_seconds: 5
  motion_wakeup: true
  display_fps: 20
  display_size: [640, 360]
  camera_timeout_seconds: 5

pilot:
  hand_in_bag:
    enabled: true
    pose_model_path: models/yolov8n-pose.pt
    object_detection_fps: 2.5
    bag_confidence: 0.35
    min_observations: 2
    window_seconds: 10
    products_zone_seconds: 60
    require_products_zone: true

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

**Análise reduzida sem pessoas (seção 9.1):** cada câmera é analisada `inference_fps` vezes por segundo enquanto há gente na imagem. Depois de `idle_after_seconds` sem nenhuma pessoa, passa a `idle_inference_fps` (1 por segundo). Com `motion_wakeup`, uma mudança na imagem (comparação barata de uma miniatura de 96×54 em tons de cinza) antecipa a análise, e a primeira pessoa encontrada devolve a câmera à frequência normal. Câmeras novas ou reconectadas começam na frequência normal. Para desligar a redução, use `idle_inference_fps` igual a `inference_fps`. O efeito aparece nas métricas como `analyses_per_second` menor nas câmeras vazias (`detector/scheduling.py`).

`capture.connection` é uma configuração avançada do sistema. Para fontes de rede, o VIGIL.AI limita a abertura do stream, a espera por quadro e as tentativas de reconexão. Quando uma câmera cai, as tentativas seguem um backoff de `reconnect_initial_seconds` até `reconnect_max_seconds`; após `reconnect_stable_seconds` de vídeo estável, a próxima falha volta ao intervalo inicial.

O Telegram envia alertas imediatos para até 10 casos por loja em cada hora. O resumo dos excedentes sai ao fechar a hora. O revisor responde ao resumo com `/clipes` para pedir até cinco evidências disponíveis por vez. A fila inclui a imagem da retirada quando o quadro está disponível no buffer. Ocorrências pendentes há pelo menos 48 horas recebem destaque no painel local.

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

O teste de uma fonte captura as falhas do OpenCV sem encerrar o configurador. A resposta informa um código técnico, como `SOURCE_OPEN_FAILED`. O log do teste usa somente nome da câmera, operação, tipo e código; durante o monitoramento, o leitor isolado transmite o código da falha ao núcleo, que registra nome, código, tentativa e espera para reconexão. O stderr bruto desse leitor é descartado, evitando duplicação e vazamento de dados da fonte. Em desenvolvimento, as mensagens aparecem somente no terminal. Na versão instalada, os arquivos ficam em `logs\` na pasta de dados: `core-AAAA-MM-DD-NNN.log` registra processamento e eventos/casos; `configurator-AAAA-MM-DD-NNN.log` registra o painel e revisões; `mediamtx-AAAA-MM-DD-NNN.log` registra o receptor RTMP. A saída bruta dos serviços fica em `logs\services\`. Cada família abre um novo arquivo ao mudar o dia ou atingir 10 MiB; arquivos com mais de 35 dias são removidos, para cobrir os 30 dias do piloto, e cada família fica abaixo de aproximadamente 110 MiB. Sob muitas falhas, o limite de espaço pode eliminar logs antes de 35 dias. Dados e vídeos de ocorrências têm retenção separada.

### Métricas do piloto

O núcleo mede o que o piloto precisa avaliar e grava em `logs\metricas\metricas-AAAA-MM-DD.jsonl`, uma linha JSON por medição, por 90 dias. Em desenvolvimento, a pasta fica em `logs\metricas\` na raiz do projeto. As linhas contêm só números e identificadores de câmera e de caso, sem endereços nem credenciais.

| `kind` | Quando | Campos principais |
|---|---|---|
| `core_started` / `core_stopped` | Início e encerramento normal do núcleo | `version`, `cameras` |
| `performance` | A cada 5 minutos | CPU média e máxima do VIGIL.AI (núcleo e leitores de captura) e do computador, memória máxima; por câmera, quadros recebidos e análises por segundo, tempo médio e máximo de análise e quadros descartados na gravação |
| `camera_outage` | Fim de cada período sem imagem, mesmo curto e sem alerta | `camera_id`, `since`, `until`, `seconds` |
| `delivery` | Alerta ou clipe entregue ao Telegram | `case_id`, `message` (`alert` ou `evidence`), `seconds` desde a saída do cliente, `attempts` |
| `disk` | A cada hora, na rotina de retenção | `free_bytes` e `total_bytes` do disco das gravações, `recordings_bytes` ocupados pela pasta de gravações |

O mesmo resumo de desempenho aparece no `core-*.log`, e a entrega registra "Caso … entregue N s após a saída". O valor ao vivo, medido nos últimos 5 segundos, fica em `performance` no `runtime_status.json`. Um intervalo sem linhas `performance` indica que o núcleo esteve parado; se faltar `core_stopped` antes do `core_started` seguinte, o encerramento foi abrupto (falha ou desligamento). O tempo de `evidence` inclui a espera pelo vídeo posterior à saída e, para clipes retidos pela cota, a espera até a liberação. Para comparar esses números com as metas do piloto, use `scripts/relatorio_piloto.py`, descrito em [docs/desenvolvimento/PILOTO.md](docs/desenvolvimento/PILOTO.md#relatório-do-piloto).

## Verificações antes de um commit

```powershell
python -m unittest discover -s tests -v
python -m py_compile app.py setup_server.py runtime_paths.py licensing.py capture\capture.py capture\worker.py capture\health.py capture\redaction.py observability\metrics.py scripts\relatorio_piloto.py scripts\benchmark_detector.py scripts\exportar_openvino.py scripts\testar_mao_na_bolsa.py detector\pose.py detector\scheduling.py events\hand_in_bag.py tracking\reid.py tracking\visits.py events\interactions.py events\visit_rules.py events\exit_watcher.py recording\continuous.py recording\cases.py recording\review.py integrations\outbox.py integrations\telegram.py
git status --short
```

Não inclua ambiente virtual, clipes, estados de execução, caches, builds ou credenciais no commit. O `.gitignore` do projeto já cobre esses artefatos. Se um cliente fornecer uma configuração real, remova usuários, senhas, IPs públicos e URLs privadas antes de compartilhá-la.

## Desempenho do detector

O detector (`yolov8n`) e o pose (`yolov8n-pose`) rodam por padrão com o **OpenVINO INT8 na CPU**: os mesmos pesos, quantizados (as contas usam números de 8 bits, que o processador calcula mais rápido). Medições num i5-11400H, com câmera RTSP e o núcleo completo:

| | PyTorch | OpenVINO INT8 |
|---|---|---|
| Núcleo, 4 processadores lógicos (simula o mini PC) | 100 a 119 ms por análise | **61 a 62 ms** |
| Núcleo, 12 processadores lógicos | 61 a 66 ms | **29 a 33 ms** |
| Benchmark, 4 processadores: detector / pose | 58 / 61 ms | **34 / 33 ms** |
| Carga com 4 câmeras cheias de gente e a regra de mão na bolsa (4 processadores) | 1,80 | **1,01** |
| Regra de mão na bolsa, 182 vídeos: furtos / alarmes falsos | 53 de 92 / 11 de 90 | **54 de 92 / 10 de 90** |

A carga de 1,01 ainda passa da meta de 0,7 da seção 9.1 no pior caso. No uso real a média é menor, porque câmeras sem ninguém são analisadas 1 vez por segundo; o hardware do mini PC precisa ser confirmado com o benchmark e as métricas.

- Os modelos INT8 ficam em `models/yolov8n_int8_openvino_model/` e `models/yolov8n-pose_int8_openvino_model/`, ignorados pelo Git. Em desenvolvimento, gere-os com `.\venv\Scripts\python.exe scripts\exportar_openvino.py`; a build os gera sozinha para o instalador.
- A quantização é calibrada com o COCO128 (128 fotos públicas do COCO, padrão do Ultralytics para INT8), baixado uma vez para `state/` e conferido por SHA256. Só as imagens são usadas, sem anotações, porque as do COCO128 não têm os pontos do corpo do pose. A ferramenta da Intel que quantiza (NNCF) é instalada em `state/nncf-<versão>` com as versões de `scripts/requirements-int8.txt`, fora do ambiente do projeto, para não levar SciPy e outras bibliotecas ao instalador.
- Sem o modelo INT8, com ele exportado para outro `detector.imgsz` ou se ele não carregar, o núcleo usa o PyTorch e registra o motivo no `core-*.log`. O log de início sempre informa o motor (`Detector: motor OpenVINO INT8 na CPU`). `VIGILAI_DETECTOR_BACKEND=pytorch` no `config\vigilai.env` força o PyTorch.
- O OpenVINO é sempre executado na CPU (`detector.detector.OpenVINOModel`), por dois problemas do Ultralytics encontrados na Alpha 0.4.1:
  - sem um dispositivo explícito, ele compila para AUTO, que passa a inferência para a placa de vídeo integrada. Com poucas análises por segundo, a placa adormece entre elas e algumas inferências passaram de 1 s;
  - ler os nomes das classes antes da primeira análise monta uma cópia extra do modelo em AUTO, que deixava cada inferência cerca de 20 ms mais lenta com 4 processadores. Por isso a primeira análise é feita na CPU logo ao carregar.

**Histórico.** A Alpha 0.4.1 adotou o OpenVINO comum (FP32) com base num benchmark que o mostrava 1,8 vez mais rápido. A medição estava errada: o OpenVINO rodava na placa de vídeo, que limitar os processadores não limita, e as chamadas seguidas a mantinham acordada. No núcleo ele ficou mais lento (213 a 245 ms por análise). Forçado na CPU, o OpenVINO FP32 empatou ou perdeu para o PyTorch; o ganho veio da quantização INT8.

### Benchmark do detector

`scripts\benchmark_detector.py` mede, na máquina em que roda e com o motor do núcleo, o detector pelo mesmo `Detector.detect` do núcleo (com o rastreamento) e o pose da regra de mão na bolsa. O objetivo é confirmar, no hardware candidato a mini PC, quantas câmeras cabem na meta de CPU.

```powershell
.\venv\Scripts\python.exe scripts\benchmark_detector.py --video clipe.mp4 --cameras 4 --fps 5
.\venv\Scripts\python.exe scripts\benchmark_detector.py --cpus 4     # simula um computador com 4 processadores lógicos
.\venv\Scripts\python.exe scripts\benchmark_detector.py --comparar   # mede também o PyTorch
```

O resultado mostra o tempo mediano e o p95 do detector e do pose, a carga para as câmeras informadas com e sem a regra (segundos de processamento por segundo de vídeo; 1,0 ocupa todo o tempo do núcleo) e quantas câmeras com gente cabem na meta de 0,7. As chamadas têm uma pausa de 0,1 s entre si, como no núcleo: chamadas seguidas sem pausa podem dar números melhores que o uso real, como aconteceu com o OpenVINO na 0.4.1. Com `--comparar`, o resultado diz qual motor foi mais rápido e, se for o PyTorch, como forçá-lo. Sem `--video`, o script usa um clipe de `events/clips` ou quadros sintéticos. `--json` grava os números. A carga não inclui decodificação, gravação nem reidentificação, então a real é um pouco maior. Na versão instalada, sem Python, o equivalente são as métricas de desempenho (`analysis_ms_avg` e `analyses_per_second` em `logs\metricas`): anote os valores, troque o motor com `VIGILAI_DETECTOR_BACKEND`, reinicie o núcleo e compare.

## Build para distribuição

O build depende do PyInstaller e das dependências instaladas no ambiente virtual. Os arquivos `.spec`, `build/`, `dist/` e `.release-work/` são saídas locais e estão ignorados no Git. Gere uma build somente quando houver uma versão para entregar:

**Licenciamento do codificador:** `imageio-ffmpeg` inclui um executável FFmpeg com `--enable-gpl --enable-version3` e `libx264`. A licença BSD do wrapper Python não cobre esse executável. Antes de distribuir comercialmente um pacote com ele, verifique os avisos, licenças e disponibilização do código-fonte correspondente conforme as [orientações do FFmpeg](https://ffmpeg.org/legal.html). Esta alteração ainda não foi validada em uma build comercial. Consulte [CODIFICADOR-H264.md](docs/desenvolvimento/CODIFICADOR-H264.md).

```powershell
.\scripts\build-release.ps1 --name alpha-0.4.0
```

`--name` é obrigatório e recebe o identificador da versão. Por exemplo, `--name alpha-0.4.0` gera em `dist/` o instalador `VigilAI-alpha-0.4.0-Setup.exe` e `VigilAI-alpha-0.4.0-SHA256SUMS.txt`, com o hash para conferir o arquivo entregue.

**Câmeras por plano:** a build grava em `VERSION.json` quantas câmeras ativas o plano permite, por padrão 4. Para um plano maior, gere o instalador com `--cameras N` (de 1 a 64), por exemplo `.\scripts\build-release.ps1 --name alpha-0.5.0 --cameras 8`, e use um nome que identifique o plano. O `VERSION.json` fica em `C:\Program Files\VIGIL.AI`, que só administradores alteram. O painel recusa ativar uma câmera além do limite, e o núcleo usa só as primeiras câmeras ativas da configuração, na ordem do cadastro, e registra no log as ignoradas. Câmeras desativadas não contam. Em desenvolvimento, sem `VERSION.json`, o limite é 4, ou o valor de `VIGILAI_CAMERA_LIMIT`. A regra fica em `licensing.py`; mais tarde, uma licença assinada pela equipe ou pela nuvem substitui essa leitura.

Para versões de teste, use nomes que não se confundam com entregas, como `alpha-0.4.0-teste1`. A build executa os testes automatizados antes de empacotar e para se algum falhar. `--skip-tests` pula essa etapa; use só para diagnóstico.

Durante a build, o terminal mostra cada etapa, o progresso e o tempo gasto. `--verbose` exibe ao vivo a saída completa dos testes, do PyInstaller e do Inno Setup. Em qualquer caso, a saída completa fica em `dist/VigilAI-<versão>-build.log`. Em caso de falha, o terminal mostra as últimas linhas da ferramenta que falhou. O mesmo script roda no GitHub Actions (`python scripts/build_release.py --name <versão>`), com a saída agrupada por etapa e um resumo no fim do job. Veja o modelo de workflow em [INSTALADOR.md](docs/desenvolvimento/INSTALADOR.md).

O instalador exige o **Inno Setup 6** na máquina de build (`winget install JRSoftware.InnoSetup`, ou indique o `ISCC.exe` em `VIGILAI_ISCC`). O script do instalador fica em `installer/vigilai.iss`. A build baixa e verifica por SHA256 o MediaMTX e o WinSW, o executável que registra os serviços, e guarda os dois em `state/`.

O núcleo e o configurador são gerados pelo PyInstaller no modo pasta (`--onedir`). Assim eles iniciam sem descompactar arquivos temporários. Cada pacote inclui `VERSION.json` com a versão, o commit e a indicação de alterações locais sem commit no momento da build.

Cada build copia `config/config.template.yaml` para o pacote. Assim, o cliente sempre recebe uma instalação zerada, mesmo que o desenvolvedor tenha câmeras cadastradas no `config/config.yaml` local.

O script mostra uma barra de progresso por etapas. O percentual é uma estimativa baseada nas fases informadas pelo PyInstaller. O processo pode demorar por causa do PyTorch, torchvision, OpenCV, YOLO e do modelo incluído.

Valide o instalador em uma máquina limpa antes de enviá-los ao sócio ou a um cliente. O manual `docs/cliente/LEIA-ME.txt` e as notas da atualização `docs/cliente/NOTAS-DA-VERSAO.txt` são incluídos na raiz do pacote. A build atualiza a versão exibida nos dois documentos de acordo com o valor informado em `--name`.

Antes de gerar uma nova entrega, atualize `docs/cliente/NOTAS-DA-VERSAO.txt` com as mudanças, correções e limitações daquela versão. Esse arquivo é voltado ao cliente; não inclua detalhes internos, senhas, URLs ou informações de desenvolvimento.

## Próximos passos fora do Alpha

Inferência em serviço/cloud, autenticação, criptografia de credenciais, atualização automática e remota, assinatura de código do instalador, suporte robusto a múltiplos canais de NVR e validação das regras com vídeos reais devem ser planejados antes de uma versão Beta comercial.
