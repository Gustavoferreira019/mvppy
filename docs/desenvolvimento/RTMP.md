# RTMP no VIGIL.AI

O configurador oferece dois fluxos:

- **Câmera que envia RTMP:** o VIGIL.AI recebe a publicação. O pacote Windows inclui o MediaMTX, iniciado e supervisionado pelo configurador. O núcleo lê o vídeo pelo endereço local `rtmp://127.0.0.1:1935/live/<chave>`.
- **Stream RTMP/RTMPS (URL de leitura):** o vídeo já está disponível em outro servidor. O usuário informa a URL completa; o VIGIL.AI lê esse stream.

## Fluxo de câmera que envia RTMP

```mermaid
flowchart LR
    A[Aplicativo da câmera] -->|publica na porta 1935| B[Receptor integrado ao VIGIL.AI]
    B -->|leitura local| C[Núcleo de análise]
    B -->|prévia| D[Configurador]
```

1. Em **Adicionar câmera**, escolha **Câmera que envia RTMP** e informe um nome.
2. Confirme o IP ou nome deste computador alcançável pela câmera e clique em **Gerar endereço para câmera**. O configurador cria uma chave aleatória exclusiva e reserva o canal `live/<chave>`.
3. Copie a URL exibida, por exemplo `rtmp://192.168.1.10:1935/live/<chave>`, para o aplicativo da câmera e ative a transmissão. Se o aplicativo separar servidor e chave, use `rtmp://192.168.1.10:1935/live` como servidor e `<chave>` como chave, conforme o formato exigido pelo modelo. `127.0.0.1` não é o endereço a colocar na câmera.
4. O painel consulta o receptor e só libera a prévia e o cadastro após receber um quadro real. Enquanto isso, mostra **Aguardando transmissão**.
5. Ajuste detecções, áreas e tempos e salve. O YAML guarda a fonte local e a chave. Na edição, a fonte vinculada aparece somente para leitura. Ao reiniciar, o receptor restaura os canais salvos; ao excluir, o canal é revogado. Canais provisórios expiram após 20 minutos.

Se a publicação cair, o núcleo trata essa fonte como indisponível e tenta reconectar. Ao voltar a publicar, o canal salvo continua o mesmo. Cada câmera tem chave e estado próprios.

## Desenvolvimento e empacotamento

Execute uma vez no ambiente de desenvolvimento:

```powershell
.\venv\Scripts\python.exe scripts\fetch_mediamtx.py
```

O script baixa o MediaMTX Windows v1.21.3, verifica o SHA256 fixado em `integrations/mediamtx_distribution.py` e guarda binário e licença em `state/mediamtx/`. O build de release executa essa preparação automaticamente e inclui `mediamtx.exe` e `LICENSE-MediaMTX.txt` no ZIP, na pasta `configurator/`. O cliente não instala nem abre o receptor separadamente. O script antigo `scripts/prepare_rtmp_ingest.py` permanece apenas para ensaios manuais independentes do configurador.

O configurador gera `state/mediamtx-managed.yml` com caminhos exatos para canais salvos e provisórios, permite publicação apenas nesses caminhos, limita a leitura e a API ao localhost e atualiza a configuração em execução. O processo é supervisionado e encerrado junto com o configurador por um Windows Job Object. No pacote, diagnósticos ficam nos arquivos diários `core/logs/mediamtx-*.log` e `core/logs/configurator-*.log`; em desenvolvimento, aparecem no terminal.

## Limites da implantação

O fluxo integrado usa RTMP na porta TCP 1935 **sem TLS**. Ele está preparado para a mesma rede privada da câmera. Libere a porta no firewall somente para os IPs necessários. Para receber vídeo pela internet, ainda é preciso definir endereço público, roteamento e transporte protegido (por exemplo VPN ou terminação RTMPS) antes de instalar em cliente. Informar um domínio no painel apenas altera a URL mostrada; não cria essa infraestrutura.

O recurso depende de a câmera permitir configurar um destino RTMP personalizado. Uma câmera que só publica para o serviço fechado do fabricante não pode ser cadastrada por esse fluxo. A compatibilidade de modelos Mibo específicos ainda requer teste em equipamento real.

Referências: [Intelbras Mibo Smart RTMP](https://backend.intelbras.com/sites/default/files/2025-02/Mibo%20Smart%20-%20RTMP.pdf), [MediaMTX publicação RTMP](https://mediamtx.org/docs/publish/rtmp), [configuração do MediaMTX](https://mediamtx.org/docs/features/configuration), [versão fixada](https://github.com/bluenviron/mediamtx/releases/tag/v1.21.3).
