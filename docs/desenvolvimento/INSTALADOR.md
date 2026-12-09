# Instalador do Windows

O instalador `VigilAI-<versão>-Setup.exe` é gerado por `.\scripts\build-release.ps1 --name <versão>` a partir de `installer/vigilai.iss`. A build exige o Inno Setup 6 na máquina (`winget install JRSoftware.InnoSetup`).

O instalador permite 4 câmeras ativas. `--cameras N` gera um instalador para um plano com outro limite, gravado em `VERSION.json` (ver "Câmeras por plano" no README).

## Etapas e logs da build

A build executa, nesta ordem:

1. testes automatizados (omitidos com `--skip-tests`);
2. download ou verificação por SHA256 do MediaMTX e do WinSW, guardados em `state/`;
3. modelos de detecção e de pose quantizados para OpenVINO INT8 (`scripts/exportar_openvino.py`), incluídos em `core\models\` do instalador. Na primeira vez, baixa as imagens de calibração (COCO128, conferido por SHA256) e instala a ferramenta de quantização em `state/`;
4. painel com PyInstaller;
5. núcleo com PyInstaller;
6. instalador com o Inno Setup;
7. hash SHA256 do instalador.

No terminal aparecem a etapa atual, uma barra de progresso do PyInstaller e o tempo de cada etapa. `--verbose` mostra ao vivo a saída completa de cada ferramenta. A saída completa sempre fica em `dist/VigilAI-<versão>-build.log`. Em caso de falha, o terminal mostra as últimas linhas da ferramenta que falhou e a build termina com código diferente de zero.

## GitHub Actions

O GitHub Actions mostra cada job e cada etapa com o log ao vivo. O script detecta o Actions (`GITHUB_ACTIONS=true`) e, nesse caso:
- sempre mostra a saída completa, em uma seção recolhível por etapa;
- marca a falha como anotação de erro;
- grava um resumo com versão, hash, commit e duração na página do job;
- expõe `installer`, `sha256` e `log` como saídas do passo.

Modelo de workflow, ainda **não ativado** no repositório. Para ativar, salve-o como `.github/workflows/instalador.yml`:

```yaml
name: Instalador
on:
  push:
    tags: ["alpha-*"]
  workflow_dispatch:
    inputs:
      name:
        description: "Nome da build (ex.: alpha-0.4.0-teste1)"
        required: true

jobs:
  build:
    runs-on: windows-latest
    timeout-minutes: 90
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
          cache: pip
      - run: python -m pip install -r requirements.txt
      - name: Inno Setup
        run: |
          if (-not (Test-Path "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe")) {
            choco install innosetup -y --no-progress
          }
      - uses: actions/cache@v4
        with:
          path: |
            state/mediamtx
            state/winsw
            state/*.zip
          key: componentes-${{ hashFiles('scripts/build_release.py', 'integrations/mediamtx_distribution.py') }}
      - id: build
        run: python scripts/build_release.py --name "${{ inputs.name || github.ref_name }}"
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: instalador-${{ inputs.name || github.ref_name }}
          path: |
            dist/*-Setup.exe
            dist/*-SHA256SUMS.txt
            dist/*-build.log
```

Use tags no formato `alpha-0.4.0`, porque a versão exibida no manual e nas notas sai desse nome. O artefato também inclui o log quando a build falha. Antes de ativar, confira se o runner Windows atual já traz o Inno Setup e quanto tempo a build leva, porque minutos em Windows contam em dobro na cota do GitHub. A assinatura de código entra depois, com o certificado guardado nos *secrets* do repositório.

## O que é instalado

| Item | Local | Atualização |
|---|---|---|
| Programa: núcleo, painel, MediaMTX, modelos e manuais | `C:\Program Files\VIGIL.AI` | Substituído |
| Dados: `config\`, `events\`, `state\`, `logs\`, prévias e status | Pasta escolhida, padrão `C:\ProgramData\VIGIL.AI` | Preservados |
| Serviço `VigilAICore` (VIGIL.AI Núcleo) | `services\VigilAICore.exe` (WinSW) | Parado e reiniciado |
| Serviço `VigilAIConfig` (VIGIL.AI Painel, inclui o receptor RTMP) | `services\VigilAIConfig.exe` (WinSW) | Parado e reiniciado |
| Manual (`LEIA-ME.txt`) e notas da versão | Pasta do programa, com atalhos no menu Iniciar. O manual também pode ser aberto ao fim da instalação | Substituídos |
| Atalhos: painel, manual, notas, pasta de dados, desinstalação | Menu Iniciar e, opcionalmente, o painel na área de trabalho | Recriados |
| Regra de firewall `VIGIL.AI RTMP` (TCP 1935, só `mediamtx.exe`) | Opcional, desmarcada por padrão | Recriada conforme a opção |

O programa encontra a pasta de dados por `data-dir.txt`, gravado na pasta do programa, e pela variável `VIGILAI_DATA_DIR` definida nos serviços. O caminho também fica em `HKLM\Software\VIGIL.AI\DataDir`, que a próxima instalação usa como padrão.

Os serviços rodam como Sistema Local, iniciam com o Windows sem login e são reiniciados após 10, 30 e 60 segundos em caso de falha. A contagem de falhas zera após uma hora. A saída dos executáveis vai para `logs\services` na pasta de dados. Os logs próprios continuam em `logs\core-*.log` e `logs\configurator-*.log`, guardados por 35 dias, e as métricas do piloto em `logs\metricas\`, por 90 dias.

A pasta de dados fica acessível só para o Sistema e para administradores, porque guarda gravações e credenciais. Para abri-la no Explorer, aceite o pedido de permissão de administrador.

## Credenciais

Serviços não enxergam as variáveis de ambiente do usuário. Preencha `config\vigilai.env` na pasta de dados, criado pela instalação com os nomes comentados:

```
VIGILAI_HUB_URL=https://...
VIGILAI_HUB_INSTALLATION_ID=...
VIGILAI_HUB_INSTALLATION_KEY=...
```

O mesmo arquivo aceita `VIGILAI_DETECTOR_BACKEND=pytorch`, que troca o motor do detector e do pose (padrão: OpenVINO INT8 na CPU); o motor em uso e o motivo de uma troca aparecem no `core-*.log`. Somente nomes `VIGILAI_*` são aceitos, e variáveis do sistema têm prioridade. Depois de alterar, reinicie os serviços (`Restart-Service VigilAIConfig, VigilAICore` em um PowerShell de administrador).

## Linha de comando

```powershell
# Instalação silenciosa com pasta de dados em outro disco
.\VigilAI-alpha-0.4.0-Setup.exe /VERYSILENT /DATADIR="D:\VIGIL.AI"

# Desinstalação silenciosa mantendo os dados
& "C:\Program Files\VIGIL.AI\unins000.exe" /VERYSILENT

# Desinstalação silenciosa apagando também os dados
& "C:\Program Files\VIGIL.AI\unins000.exe" /VERYSILENT /PURGE
```

Pela interface, a desinstalação fica em **Painel de Controle → Programas e Recursos** ou em **Configurações → Aplicativos**, e pergunta se os dados devem ser apagados. A resposta padrão é manter. A remoção apaga somente o que o VIGIL.AI cria na pasta de dados (`config`, `events`, `logs`, `state`, prévias e status). Gravações configuradas com caminho absoluto fora dela não são removidas.

## Limitações conhecidas

- O botão **Abrir monitoramento** exibe os quadros ao vivo em uma aba do navegador. Isso permite consultar a câmera localmente mesmo com o núcleo rodando como serviço do Windows.
- O instalador e o WinSW não são assinados digitalmente. O Windows mostra "editor desconhecido" ao instalar.
- O pacote portátil (ZIP com launcher) das versões até a Alpha 0.3.3 foi descontinuado, e o instalador não importa uma instalação feita com ele. Para migrar, feche o VIGIL.AI antigo, instale a nova versão, pare os serviços (`Stop-Service VigilAICore, VigilAIConfig`), copie `core\config\config.yaml` e `core\events\` da pasta antiga para a pasta de dados, inicie os serviços e apague a pasta antiga.
- A saída bruta dos processos em `logs\services` não passa pelo filtro de credenciais dos logs do programa e pode conter endereços de câmera em mensagens nativas do OpenCV/FFmpeg. Revise esses arquivos antes de compartilhá-los.
- Não há atualização remota. A atualização é feita executando o novo instalador na máquina.

## Roteiro de validação

Execute em uma máquina de teste com Windows 10 ou 11, sem instalação anterior.

1. **Instalação:** instale com as opções padrão. Confirme:
   - os serviços em `Get-Service VigilAI*`, ambos em execução e com início automático;
   - o painel abrindo pelo atalho;
   - os atalhos do manual e das notas da versão abrindo os textos com a versão correta;
   - o VIGIL.AI na lista do Painel de Controle com a versão correta.
2. **Pasta de dados:** confira `config\config.yaml` criado, logs em `logs\` e nenhum arquivo de dados em `C:\Program Files\VIGIL.AI` além de `data-dir.txt`.
3. **Cadastro:** cadastre uma câmera e uma área e salve. Reinicie o Windows **sem fazer login** e confirme pelo celular ou pelo log que o núcleo voltou a processar.
4. **Falha:** encerre `VigilAI-Core.exe` pelo Gerenciador de Tarefas e confirme que o serviço volta em cerca de 10 segundos.
5. **Atualização:** instale uma build de teste mais nova por cima. Confirme a nova versão no Painel de Controle e a câmera e a área preservadas.
6. **Desinstalação mantendo dados:** desinstale respondendo **Não**. Confirme que não sobraram serviços, `C:\Program Files\VIGIL.AI` nem a regra de firewall, e que a pasta de dados continua.
7. **Reinstalação:** instale de novo e confirme o cadastro preservado.
8. **Desinstalação completa:** desinstale com `/VERYSILENT /PURGE` e confirme que a pasta de dados foi removida.
9. **Telegram (quando houver hub):** preencha `vigilai.env`, reinicie os serviços e valide o vínculo e um alerta.
