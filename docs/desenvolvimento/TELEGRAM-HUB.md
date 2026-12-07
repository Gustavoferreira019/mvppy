# Bot único para várias lojas

O `integrations/telegram_hub.py` é um serviço central separado do núcleo e do configurador de cada instalação. Ele é o único processo com o token do bot VIGIL.AI e o único que consulta `getUpdates`. Cada loja mantém seu próprio grupo privado. O hub associa **ID da instalação → grupo** e só envia alertas para o grupo vinculado. As instalações enviam mensagens e consultam revisões autenticadas por uma chave própria.

Atualize o hub antes de colocar em produção um painel com **Ativação da loja**. A rota autenticada `POST /v1/activation-test` envia um clipe sintético ao grupo atual. O hub só confirma o teste quando o responsável registrado toca no botão da mensagem, no grupo vinculado. O painel e o núcleo consultam esse resultado em `GET /v1/status`.

## Fluxo do instalador

O operador do VIGIL.AI provisiona as credenciais da instalação antes da visita. Na aba Telegram, o instalador salva o nome da loja. O painel exibe o link exclusivo **Adicionar bot ao grupo desta loja**. No Telegram, ele cria o grupo privado, abre esse link para adicionar o bot e inclui as pessoas do cliente. O bot recebe o código de uso único, vincula o grupo e envia a confirmação. O painel atualiza o estado automaticamente. O link vence em uma hora; recarregar a página gera outro. O instalador não precisa criar um bot nem copiar um token por cliente.

O link deve ser aberto por um administrador do grupo. Após o vínculo, um administrador responde a uma mensagem da pessoa responsável com `/revisor@NomeDoBot`. Isso define a única conta que pode concluir casos ou pedir clipes adicionais. A designação pode ser repetida para trocar o responsável e deve ser feita também nos grupos vinculados anteriormente. O hub registra a conta e atualiza a legenda da revisão com data e hora UTC. A instalação grava o resultado em `revisao.json`. Correções posteriores ficam no painel local.

## Provisionamento e execução

Crie **uma vez** o bot VIGIL.AI no BotFather. No servidor central:

```powershell
python scripts/provision_telegram_hub.py --id loja_teste_001
$env:VIGILAI_HUB_BOT_TOKEN = '<token-do-bot>'
$env:VIGILAI_HUB_CLIENTS_FILE = 'state/telegram-hub-clients.json'
python -m integrations.telegram_hub
```

O script imprime `VIGILAI_HUB_INSTALLATION_ID` e `VIGILAI_HUB_INSTALLATION_KEY` para provisionar **apenas** a instalação correspondente. O arquivo de clientes e o banco `state/telegram-hub.sqlite3` ficam fora do Git. Reinicie o hub depois de adicionar uma instalação, pois as chaves são carregadas na inicialização.

Na versão instalada, preencha `config\vigilai.env` na pasta de dados (padrão `C:\ProgramData\VIGIL.AI`) com as três variáveis abaixo, no formato `NOME=valor`, e reinicie os serviços `VigilAIConfig` e `VigilAICore`. Em desenvolvimento, antes de iniciar `run-dev.ps1`, configure no ambiente:

```powershell
$env:VIGILAI_HUB_URL = 'https://hub.exemplo.com'
$env:VIGILAI_HUB_INSTALLATION_ID = 'loja_teste_001'
$env:VIGILAI_HUB_INSTALLATION_KEY = '<chave-gerada>'
```

Para um teste na mesma máquina, use `http://127.0.0.1:8770`. Fora dela, o cliente exige HTTPS. Publique o hub atrás de um proxy TLS e mantenha o token, as chaves e o banco em armazenamento protegido. O hub atual usa `getUpdates`; uma implantação com múltiplas réplicas exigirá eleger uma única consumidora ou migrar para webhook. **O serviço não é instalado pelo instalador da loja nem está hospedado neste repositório.** Sem um hub em execução e as credenciais provisionadas, o modo de bot compartilhado não funciona.

## Entrega e isolamento

- O núcleo mantém uma fila local persistente em `state/telegram-hub-outbox.sqlite3` e retenta falhas temporárias.
- O hub verifica a chave da instalação, o grupo vinculado e o ID do caso. Ele usa a combinação instalação + caso + tipo para evitar reenviar a mesma mensagem em tentativas comuns.
- O clipe é limitado a 8 MB e é enviado ao hub em HTTPS para repasse ao Telegram. O hub não armazena o vídeo; a instalação mantém o caso localmente conforme sua política de retenção.
- O hub confere o grupo, a mensagem e a conta designada. O vínculo vigente na abertura do caso acompanha o envio, e o hub rejeita envios de vínculos anteriores.
- A fila libera até 10 casos imediatos por instalação em cada hora. Ao fechar uma hora com excedentes, envia um resumo. O responsável pode responder com `/clipes` para liberar até cinco evidências prontas por solicitação, enquanto estiverem dentro da retenção.
- O código do vínculo é guardado no hub como hash, expira em uma hora e é consumido uma vez. O painel oferece **Desvincular grupo** para interromper os próximos alertas e gerar um link novo. Mensagens já entregues permanecem no grupo anterior; o instalador deve retirar o bot desse grupo quando fizer a troca.

O modo anterior, com um bot e token por instalação, continua disponível quando `VIGILAI_HUB_URL` não está definido. Ele não deve compartilhar um mesmo token entre instalações, pois seus consumidores de `getUpdates` disputariam as respostas.

## Antes de usar com clientes

Os testes automatizados simulam a API do Telegram; ainda falta testar um bot e grupos reais, reinício do hub, falhas de rede e o fluxo completo em uma implantação HTTPS. O hub atual é uma base para piloto controlado. A provisionamento de credenciais, rotação de chaves, monitoramento operacional e cópias de segurança do banco precisam de processo de operação antes de atender clientes externos.
