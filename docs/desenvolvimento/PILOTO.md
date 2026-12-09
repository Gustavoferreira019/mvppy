# Pendências para um piloto real

Este documento guarda os pontos discutidos para o primeiro piloto em minimercado autônomo, sem atendente. Eles são critérios de validação, não funcionalidades declaradas como prontas.

## Fluxo de negócio

- Configurar áreas de Produtos, Totem e Saída nas câmeras que de fato cobrem esses lugares; registrar trechos sem cobertura e impedimentos físicos de visão.
- Testar cada Porta direcional no melhor ângulo disponível com entradas, saídas, aproximação seguida de retorno e duas pessoas em sentidos opostos. Na aba **Ativação da loja**, salvar o checklist (inclusive iluminação e placa de aviso), fazer as cenas de teste (3 pagas e 3 sem pagar, aprovadas sem caso nas pagas e com caso em pelo menos 2 das sem pagar), confirmar o clipe de teste com o responsável pela revisão no Telegram e ativar a loja. O número de cenas e o mínimo de casos ficam em `pilot.activation_scenes`. As cenas de ativação só comprovam a instalação; as 30 cenas encenadas da seção 12 continuam sendo o teste de aceitação do piloto.
- Validar em gravações reais se pessoa, item genérico, retirada, transferência, devolução, possível ocultação e saída são reconhecidos nas condições do estabelecimento. O modelo atual não identifica SKU, pagamento ou furto com certeza.
- Associar a mesma visita entre câmeras, marcando incerteza quando roupa, luz, ângulo ou oclusão impedem a associação; não fundir pessoas apenas por proximidade de tempo.
- Guardar um clipe curto ao redor da saída que gerou o caso, com 15 segundos antes e 15 depois por padrão; registrar a sequência mais longa dos fatos no JSON. Validar se a redução de resolução ainda permite revisar os itens reais da loja. Não apresentar o clipe como gravação integral da visita.
- Submeter somente casos que atingirem os critérios de suspeita à revisão humana. Registrar falso positivo, inconclusivo e confirmação informada pelo operador para medir desempenho; essa classificação não treina a IA automaticamente.
- Verificar com clientes se a entrega de pré-alerta, evidência e revisão no painel atende o tempo de resposta esperado. Consulta ao vivo fica fora deste primeiro piloto.
- Validar com bot real o modo compartilhado: cada instalação provisionada recebe um link próprio para vincular seu grupo privado; testar aviso, clipe, resposta, perda de internet e troca de grupo. O hub multicliente está implementado no código, mas ainda precisa de implantação e validação em ambiente real. O modo legado de bot exclusivo por instalação permanece disponível.

## Software e operação

- Escolher a implantação (máquina local ou nuvem) e documentar como as câmeras entregam vídeo. O pacote Windows já inclui a ingestão RTMP local; validar conectividade e compatibilidade com os modelos reais. Na nuvem ainda são necessários endereço público, roteamento e transporte protegido.
- Medir carga de CPU, memória, armazenamento, largura de banda, tempo de inferência e custo para o número de câmeras do piloto antes de definir limites comerciais.
  O núcleo já registra CPU, memória, análises por segundo e tempo de análise por câmera, o histórico de quedas de câmera, o tempo entre a saída e a entrega no Telegram e, a cada hora, o espaço livre e o volume das gravações em `logs\metricas\` (ver "Métricas do piloto" no README). O volume das gravações no piloto indica o tamanho mínimo de disco do mini PC; a retenção apaga por prazo, não por falta de espaço. Largura de banda e custo ainda são medidos à parte.
- Exercitar quedas de uma câmera, quedas simultâneas, reinício da máquina e retorno da rede; confirmar estados, reconexão, preservação de configurações e integridade das evidências.
- Medir saúde do processo, atraso do stream, fila de alertas e espaço em disco. Validar a [política de retenção](../negocio/SECAO-8-RETENCAO.md) com o volume de gravação da loja, incluindo a limpeza após reinício e o bloqueio de envios que venceram durante uma queda de rede.
- Validar autenticação e acesso ao painel, armazenamento de credenciais, publicação RTMP protegida quando houver internet, acesso às evidências e política de privacidade antes de instalar em cliente.
- Criar um protocolo de teste com câmeras, cenas encenadas e casos negativos, com critérios de aceitação mensuráveis para alarmes falsos, ocorrências perdidas e tempo até receber a evidência.

## Hardware do mini PC

Antes de escolher o mini PC do piloto, rode `scripts/benchmark_detector.py` no modelo candidato (ou num equivalente) com o número de câmeras previsto, como descrito em "Benchmark do detector" no README. Use `--comparar` para medir também o PyTorch e confirmar que o OpenVINO INT8 é mais rápido nesse processador. A meta é carga abaixo de 0,7; o resultado informa quantas câmeras com gente cabem nela, com a regra de mão na bolsa. Depois de instalado, confirme pelas métricas de desempenho (`logs\metricas`) com as câmeras reais.

## Teste da regra em vídeos

`scripts/testar_mao_na_bolsa.py` roda a regra de mão na mochila/bolsa em vídeos gravados, pelo mesmo código do núcleo (pose, detector com rastreamento e regra), e mostra em quais vídeos ela disparou, em que segundo e o tempo por análise. O uso principal é conferir as cenas encenadas da seção 12.2 (meta: 70% das retiradas sem pagamento detectadas): grave as cenas na loja, separe em pastas `furto` e `normal` e rode:

```powershell
.\venv\Scripts\python.exe scripts\testar_mao_na_bolsa.py C:\cenas --fps 5 --objetos-fps 2.5
```

Sem áreas desenhadas, o script não exige a passagem pela área Produtos, então pode disparar um pouco mais que o núcleo. Pastas com nome `furto`/`Shoplifting` e `normal` entram no resumo de acertos.

## Relatório do piloto

`scripts/relatorio_piloto.py` mostra se o piloto atingiu as metas da seção 12 da proposta de regras de negócio v0.4. É uma ferramenta **da equipe**, para decidir se o produto está pronto e o que calibrar. O dono acompanha a loja pelo Telegram e, no futuro, pelo dashboard da nuvem. O relatório pode apoiar a conversa de fim de piloto, mas não substitui o critério principal: a redução de perdas medida pela contagem de estoque.

### O que ele calcula

| Número | Meta | Origem |
|---|---|---|
| Casos abertos, por nível e por classificação | — | `caso.json` e `revisao.json` de cada caso |
| Alarmes falsos de **Revisar** por dia (classificados como Pago ou Alarme falso) | ≤ 3 | Idem |
| Casos **Revisar** concluídos em até 48 h, entre os que já completaram 48 h | ≥ 80% | Horário do caso e da primeira classificação |
| Tempo entre a saída do cliente e o clipe no Telegram (média, mediana, pior caso) | ≤ 2 min | Linhas `delivery` das métricas |
| Disponibilidade do núcleo e de cada câmera no horário da loja | ≥ 98% | Linhas `camera_outage`, `core_started`, `core_stopped` e `cameras`, mais as quedas em andamento de `state/camera_health.json` |
| CPU do computador em intervalos de 5 minutos | < 70% (seção 9.1) | Linhas `performance` |
| Espaço livre do disco (menor valor e horas abaixo de 15%) e volume das gravações | — | Linhas `disk` |

Regras de cálculo:
- Uma câmera só conta a partir do momento em que foi cadastrada no núcleo. Quando o núcleo está parado, todas as câmeras contam como sem imagem.
- Se o núcleo parou sem registrar `core_stopped` (queda de energia, falha), o tempo parado começa no último registro de métricas. O resumo de desempenho é gravado a cada 5 minutos, então o erro é de no máximo 5 minutos por queda, sempre contra a meta.
- A meta do clipe é avaliada pelo pior caso. A média e a quantidade acima de 2 minutos mostram se foi um caso isolado. Clipes retidos pelo limite de 10 casos por hora e liberados depois por `/clipes` aumentam esse tempo.
- Ficam de fora: a contagem de estoque, a taxa de detecção nas cenas encenadas (registrar à parte) e casos que já foram excluídos ou removidos pela retenção. Rode o relatório antes de os casos do período vencerem (30 dias após o evento).
- As métricas existem a partir da Alpha 0.4.1 (a 0.4.0 não foi distribuída). Instalações anteriores não têm dados de entrega, disponibilidade e CPU.

### Como rodar em desenvolvimento

```powershell
.\venv\Scripts\python.exe scripts\relatorio_piloto.py --de 2027-01-01 --ate 2027-01-30 --horario 07:00-23:00
```

Sem `--dados`, o script lê a raiz do projeto, onde o `run-dev` grava métricas e casos. Opções:
- `--de` e `--ate`: período, em AAAA-MM-DD. Sem elas, os últimos 30 dias até hoje.
- `--horario`: horário de funcionamento da loja. Só esse horário entra na disponibilidade. `22:00-02:00` atravessa a meia-noite; o padrão `00:00-00:00` é o dia inteiro.
- `--saida relatorio.txt`: grava o texto em UTF-8. Prefira essa opção a redirecionar com `>`, que no PowerShell 5.1 pode trocar acentos.
- `--json numeros.json`: grava os números para planilhas ou comparação entre lojas.
- `--casos`: pasta dos casos, quando `recording.output_dir` aponta para fora da pasta de dados.

### Como rodar para uma loja do piloto

A versão instalada não inclui Python, e a pasta de dados é restrita a administradores. Copie só os arquivos sem vídeo para uma máquina de desenvolvimento e rode o relatório nela:

1. No mini PC, pelo acesso remoto, abra um PowerShell **como administrador** e copie as métricas, os metadados dos casos e as quedas em andamento:

   ```powershell
   $origem  = "C:\ProgramData\VIGIL.AI"       # pasta de dados escolhida na instalação
   $destino = "$env:USERPROFILE\Desktop\piloto-loja1"
   robocopy "$origem\logs\metricas" "$destino\logs\metricas" *.jsonl
   robocopy "$origem\events\clips\cases" "$destino\events\clips\cases" caso.json revisao.json /S
   robocopy "$origem\state" "$destino\state" camera_health.json
   ```

   A cópia não leva vídeos, imagens, `config\` (que guarda senhas das câmeras) nem as filas do Telegram. Os arquivos copiados têm só horários, níveis, classificações e nomes de câmera.
2. Traga a pasta `piloto-loja1` para a máquina de desenvolvimento pela ferramenta de acesso remoto e apague a cópia do mini PC.
3. Rode:

   ```powershell
   .\venv\Scripts\python.exe scripts\relatorio_piloto.py --dados D:\piloto-loja1 --de 2027-01-01 --ate 2027-01-30 --horario 07:00-23:00 --saida D:\piloto-loja1\relatorio.txt
   ```

Mesmo sem vídeos, `caso.json` descreve fatos sobre pessoas na loja. Guarde a cópia só enquanto for necessária para o relatório.
