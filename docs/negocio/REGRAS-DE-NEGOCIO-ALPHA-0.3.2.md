# VIGIL.AI — regras de negócio para alinhamento entre sócios

**Base analisada:** Alpha 0.3.2 · **Situação:** documento para validação, não especificação aprovada.

**Nota de leitura:** os nomes visíveis foram atualizados de “Caixa” para “Totem” após a Alpha 0.3.2. Este documento continua descrevendo aquela base; para o recorte atual do piloto, consulte [Escopo do primeiro piloto](ESCOPO-PILOTO.md) e o README de desenvolvimento.
As regras visuais atuais da Seção 4 da proposta v0.4 e as regras em espera por dados de venda estão em [Seção 4 — autoatendimento](SECAO-4-AUTOATENDIMENTO.md).

Este documento descreve o produto que estamos construindo, o comportamento que o software **já implementa** e as decisões que ainda precisam ser fechadas. Uma hipótese gerada pelo sistema é uma **possível ocorrência para revisão humana**. Ela não é prova de furto, pagamento ou intenção de uma pessoa.

**Legenda:** **Atual** = existe no código da Alpha 0.3.2; **A validar** = existe, mas não foi comprovado em uma loja real; **Proposto** = discutido para o produto, ainda não implementado.

## 1. Problema, resultado e limite da promessa

O VIGIL.AI pretende reduzir o tempo que um responsável leva para encontrar e revisar **situações potencialmente relacionadas à retirada não paga de produtos** em um comércio. O cliente configura as câmeras e as áreas observadas; o sistema reúne indícios visuais, abre um caso quando uma regra é satisfeita, guarda um vídeo curto e oferece revisão humana. **Atual, a validar.**

O resultado entregue hoje é um **caso suspeito** com fatos registrados, não uma decisão automática de que alguém furtou. O sistema não recebe transações do totem/PDV e não verifica pagamento. O tempo observado na área Totem é apenas um indício. **Atual.**

O foco do primeiro piloto é uma loja com câmeras cobrindo produtos, totem e saída. Casas, condomínios e outros usos podem aproveitar os eventos genéricos por área, mas **as regras de possível ocorrência descritas abaixo foram pensadas para comércio**. **Proposto como recorte do piloto.**

```mermaid
flowchart LR
    A[Câmeras e áreas configuradas] --> B[Pessoas e objetos genéricos detectados]
    B --> C[Hipóteses de interação e percurso]
    C --> D{Saída com item associado e indício?}
    D -- Não --> E[Sem caso de possível ocorrência]
    D -- Sim --> F[Caso para revisão + clipe curto]
    F --> G[Painel e Telegram opcional]
    G --> H[Avaliação humana]
```

## 2. Instalação, câmeras e fontes

| Regra | Situação |
| --- | --- |
| Uma instalação nova começa sem câmeras. Só fontes cadastradas e habilitadas entram no monitoramento. Configurações salvas reaparecem ao reiniciar. | **Atual** |
| Pode-se cadastrar várias câmeras. Cada cadastro tem nome, fonte, áreas, classes de evento e duração do clipe de possível ocorrência. | **Atual** |
| Uma fonte **idêntica** já vinculada a outro cadastro é recusada. Na edição, a fonte vinculada é mostrada somente para leitura; excluir o cadastro libera a fonte. A checagem atual compara o endereço/índice salvo, não identifica fisicamente dois endereços diferentes da mesma câmera. | **Atual** |
| Cadastrar uma câmera não abre automaticamente uma janela de vídeo. Em **Câmeras cadastradas → selecionar câmera → Abrir monitoramento**, o usuário abre a exibição. Fechar a janela pelo X ou Q fecha só a exibição; o processamento continua enquanto o programa principal estiver rodando. | **Atual** |
| Um NVR não cadastra todos os canais sozinho: cada canal desejado precisa de uma fonte própria e passa a contar como um cadastro de câmera. | **Atual** |
| A venda por licença/quantidade de câmeras foi discutida, mas não existe limite de plano, cobrança ou bloqueio de cadastro no software. | **Proposto** |

### 2.1 Tipos de fonte disponíveis

| Tipo | Como entra no VIGIL.AI | Condição essencial |
| --- | --- | --- |
| Câmera IP ou canal NVR via RTSP/RTSPS | O técnico informa host, credenciais, fabricante, canal e stream; o painel monta o caminho conforme o padrão escolhido e testa uma imagem. | O equipamento deve expor uma URL compatível e estar acessível. **Atual.** |
| RTMP/RTMPS de leitura | O técnico informa a URL completa de um stream já publicado em outro servidor. | O stream precisa estar ativo e entregar quadros. **Atual.** |
| Câmera que **envia** RTMP | O painel gera uma URL exclusiva; o técnico configura essa URL como destino de publicação no equipamento. O receptor MediaMTX vem no pacote Windows e sobe quando necessário. | A câmera deve aceitar destino RTMP personalizado; o fluxo integrado atual é para rede privada, porta TCP 1935, sem TLS. **Atual.** |

Busca ONVIF e descoberta automática de câmeras de rede **não fazem parte da Alpha 0.3.2**. Uma câmera que só transmite ao serviço fechado do fabricante pode não oferecer um stream utilizável. Compatibilidade de modelos específicos, inclusive Mibo, depende de teste real. **Atual, a validar.**

Webcam USB/integrada não é oferecida no cadastro da Alpha 0.3.2. Cadastros antigos permanecem no arquivo para permitir exclusão manual, mas não entram no monitoramento. **Atual.**

### 2.2 Disponibilidade e queda

Fontes de rede possuem limites de tempo para abrir e ler, detecção de stream sem quadros e reconexão progressiva. Uma câmera desconectada não deve ser interpretada como uma pessoa saindo da loja. Uma queda de câmera prejudica a cobertura e pode deixar lacunas na evidência. **Atual, a validar em campo.**

Se o Telegram estiver ativado, uma câmera ativa sem quadros por **30 segundos** por padrão gera aviso de indisponibilidade; ao voltar, gera aviso de recuperação. Sem Telegram, o estado ainda aparece no painel/diagnóstico, mas não há aviso externo. **Atual.**

## 3. Áreas configuradas por câmera

Uma área é um **retângulo** sobre a imagem, com nome, tipo e coordenadas relativas de 0 a 1. O instalador pode criar várias áreas na mesma câmera, editá-las ou excluir a selecionada. A câmera mantém pelo menos uma área. Se áreas se sobrepõem, uma detecção pode pertencer a mais de uma. **Atual.**

| Tipo de área | Papel atual |
| --- | --- |
| **Área de interesse** | Marca uma região geral e produz eventos comuns quando classes selecionadas entram nela. Não alimenta diretamente a regra de possível ocorrência. |
| **Entrada** | Registra passagem e ajuda a contextualizar o percurso. Não é requisito técnico para abrir um caso. |
| **Produtos** | Marca prateleiras/expositores onde objetos genéricos podem iniciar uma hipótese de retirada. |
| **Totem** | Marca onde se observa a presença da pessoa com um item associado; o tempo ali **não confirma pagamento**. |
| **Saída** | Marca a passagem usada para verificar se a pessoa deixou o campo de visão e abrir um caso quando houver indícios com item associado. |

Para o piloto, recomendamos cobrir **Produtos, Totem e Saída**, mesmo que estejam em câmeras diferentes; a **Entrada** é útil para contexto. O código não exige que todos esses tipos existam antes de permitir salvar: por exemplo, sem área Totem ele pode tratar o totem como “não observado”. É preciso decidir se o configurador deverá impedir um piloto comercial com áreas essenciais ausentes. **Atual / decisão pendente.**

Exemplo de uma câmera com áreas da esquerda para a direita: **Entrada | Produtos | Totem | Saída**. A passagem por cada retângulo gera um evento de área; só a combinação de hipóteses de item e saída pode gerar um **caso de possível ocorrência**. Uma câmera também pode ter várias áreas Produtos ou vários caixas e saídas. **Atual.**

## 4. Detecções e eventos comuns

No configurador, as classes aparecem agrupadas em **Pessoa**, **Volumes pessoais** (mochila, bolsa, mala) e **Objetos comuns** (garrafa, copo, notebook, celular). A seleção por câmera controla os **eventos comuns de entrada em área**. O motor experimental de possíveis ocorrências também solicita internamente as classes de pessoa, volumes e objetos configurados para o piloto, independentemente das caixas marcadas para os eventos comuns. **Atual; a interface pode tornar essa diferença mais clara.**

O detector genérico pode reconhecer essas classes, mas não identifica automaticamente lata, marca, SKU ou toda mercadoria da prateleira. Escolher uma classe no painel não treina um modelo novo. A confiança exibida na imagem é uma estimativa do detector, não uma probabilidade de furto. **Atual.**

Quando o **centro** de uma detecção selecionada entra em uma área, é registrado um evento com câmera, área, classe, horário, confiança e ID local de rastreamento quando disponível. Permanecer na mesma área não repete o evento a cada quadro; uma nova entrada respeita um intervalo de proteção de **10 segundos** por padrão. Áreas encostadas ou sobrepostas podem registrar passagens separadas. **Atual.**

Esses eventos comuns podem produzir `original.mp4`, `analise.mp4` (com caixas e áreas) e `evento.json`. Eles **não são enviados ao Telegram apenas por terem ocorrido**. Seus segundos antes/depois são globais na configuração atual: salvar esses campos na edição de qualquer câmera altera o valor usado por todas. A duração do clipe de **possível ocorrência**, por outro lado, é por câmera. **Atual; configuração por câmera para clipes comuns é decisão pendente.**

## 5. Pessoa e objeto ao longo do percurso

### 5.1 Identidade temporária

Cada câmera acompanha pessoas com IDs locais. O VIGIL.AI tenta relacionar rastros de câmeras distintas por **aparência visual e tempo**, criando um ID temporário de visita. Pessoas que aparecem simultaneamente não devem ser fundidas como uma só. Quando a associação é fraca ou ambígua, o caso pode ser marcado como incerto; o ID **não identifica civilmente ninguém**. **Atual, a validar em campo.**

Não há mapa explícito da loja ou ordem fixa “Entrada → Produtos → Totem → Saída” que o operador configure hoje. A associação entre câmeras pode falhar com roupas parecidas, pouca luz, oclusões, ângulos diferentes ou intervalo longo entre imagens. **Atual.**

O vínculo do **mesmo produto físico** entre câmeras também não é garantido. O motor relaciona episódios de item à visita temporária da pessoa, mas a detecção e o rastreamento visual do objeto ocorrem em cada câmera. Uma hipótese de transferência ou devolução registrada em outra câmera depende de associação correta de pessoas e fatos; ela pode não ser registrada ou pode estar errada. **Limite atual, a validar em campo.**

### 5.2 Hipóteses de interação com item

O motor atual acompanha **objetos detectáveis de classes genéricas** que aparecem primeiro numa área Produtos. Ele registra hipóteses, não ações comprovadas: **Atual, a validar.**

| Fato registrado | Evidência usada atualmente |
| --- | --- |
| **Retirada** | Objeto detectado na área Produtos se move após aparecer próximo de uma pessoa. |
| **Transferência** | O mesmo objeto passa a aparecer de modo estável próximo de outra pessoa; o “responsável atual” pelo item muda, mas os participantes anteriores permanecem no caso. |
| **Devolução** | O objeto volta a aparecer sozinho próximo de sua posição original na área Produtos. |
| **Item deixado para trás** | O objeto fica visível sem pessoa próxima em outro local. |
| **Possível ocultação** | O objeto deixa de ser detectado perto de bolsa, mochila ou mala associada à pessoa. Isso não cobre de modo confiável roupa, bolsos ou toda perda de visibilidade. |

Se o item não for detectado na prateleira, o sistema pode **não criar o episódio de item** e perder uma ocorrência. Se várias pessoas ou itens se sobrepõem, a atribuição pode ser incerta ou incorreta. Uma embalagem que sai de vista pode ter sido coberta por outra pessoa, caído ou voltado à prateleira sem que a câmera veja. **Limites atuais.**

## 6. Regra que abre uma possível ocorrência

Uma pessoa com **item ainda associado a ela** precisa passar por uma área **Saída** e deixar de ser vista por aproximadamente **3 segundos**, sem a câmera de saída estar desconectada. Quando a pessoa reaparece ou retorna para dentro, a saída pendente é cancelada. Desaparecer da imagem não comprova que ela saiu fisicamente da loja. **Atual.**

Nesse momento, para cada item ainda associado à pessoa, o motor usa as seguintes regras. **Atual, a validar:**

| Situação observada | Resultado atual |
| --- | --- |
| Nenhum item foi associado à pessoa, ou o item foi marcado como devolvido/deixado para trás | **Não abre caso** por esse item. |
| Item associado e nenhuma presença da pessoa no Totem foi observada | **Abre caso** para revisão: `caixa_nao_observado`. |
| Item associado e tempo observado no Totem **menor que 15 segundos** por padrão | **Abre caso** para revisão: `tempo_no_caixa_curto`. |
| Item associado e hipótese de ocultação, mesmo com tempo maior no Totem | **Abre caso** para revisão: `possivel_ocultacao`. |
| Item associado, Totem observado por pelo menos o tempo mínimo, sem hipótese de ocultação | **Não abre caso** com a regra atual, mesmo sem confirmação de pagamento. |

O tempo de Totem é contado para **cada item** durante amostras contínuas da pessoa naquela área. Se ela sai, a contagem pausa; se volta, pode continuar. Um novo item pego no Totem inicia seu **próprio** tempo, sem apagar o histórico dos itens anteriores. O padrão de **15 segundos** está no YAML; não há um controle específico desse limite no configurador. O limite deve ser calibrado em testes reais. **Atual / decisão pendente.**

Se vários itens suspeitos pertencem à mesma pessoa na saída, o motor produz **um caso** com esses itens e suas razões. Transferências registradas acrescentam participantes ao histórico; a saída considerada é a da pessoa que ficou associada ao item. Pessoas sem item suspeito não entram automaticamente nesse caso. A possibilidade de **outra pessoa pagar** pelo item não pode ser confirmada sem dados de pagamento ou evidência visual suficientemente clara. **Atual / limite atual.**

O sistema **não** abre caso apenas porque uma pessoa entrou, carregou uma mochila, pegou um objeto sem que isso fosse percebido pelo detector ou passou perto da saída. Também não classifica um caso como furto confirmado. **Atual.**

## 7. Evidência: dois tipos de gravação

### 7.1 Clipes comuns de passagem por área

Qualquer evento de classe selecionada entrando numa área pode iniciar um clipe comum daquela câmera. Novas passagens durante a gravação prolongam o final até o limite máximo de evento, **60 segundos** por padrão. Há vídeo original, vídeo analisado com marcações e uma linha do tempo em JSON. **Atual.**

Os arquivos ficam em uma pasta da câmera; dentro dela, `incidents/` guarda os vídeos **uma única vez**. Cada área nomeada tem uma pasta com `area.json` e referências leves aos incidentes que passaram por ela. Se duas áreas tiverem o mesmo nome, o ID da área diferencia os diretórios. O nome da área é o nome escolhido no painel, não um papel fixo como “Entrada”. **Atual.**

### 7.2 Caso de possível ocorrência

Ao abrir o caso, o VIGIL.AI registra os fatos e aguarda os quadros posteriores. O vídeo de evidência é **um clipe em torno da saída observada**: padrão **30 segundos**, sendo **15 antes + 15 depois**. A duração total pode ser ajustada de **2 a 60 segundos por câmera**; a câmera que observa a saída define a duração aplicada ao caso. O painel mostra o caso enquanto o clipe está gravando ou sendo montado. **Atual.**

O clipe tenta incluir as câmeras presentes nos fatos do caso **somente dentro dessa mesma janela de tempo**. Ele não é uma montagem de toda a visita, desde a entrada ou a retirada até a saída. A sequência mais longa dos fatos permanece nos metadados do caso; se faltarem quadros, o clipe pode ficar menor e o caso registra a lacuna. A imagem de uma câmera ausente pode aparecer preta no vídeo combinado. O buffer temporário é limitado a **5 quadros/s, 960 × 540 e até 15 minutos** por câmera. Qualidade e legibilidade dos itens ainda precisam de validação real. **Atual, a validar.**

O caso guarda `caso.json`, segmentos preservados e `evidencia.mp4` quando possível. Casos e clipes comuns **não têm expiração automática** atualmente; é necessária uma política de retenção antes da operação contínua. **Atual / decisão pendente.**

## 8. Alertas, Telegram e revisão humana

O painel permite abrir **Revisar ocorrências**, ver os indícios e baixar o clipe. Uma pessoa pode classificar o caso como **Possível furto**, **Alarme falso** ou **Inconclusivo** e escrever uma observação. A decisão e o horário ficam em `revisao.json`. O painel atual não registra a identidade do revisor; uma nova classificação pode substituir a anterior. A classificação não treina a IA automaticamente. **Atual.**

Telegram é **opcional e desligado por padrão**. Para o piloto, uma instalação se vincula a **um grupo privado** por um bot criado à parte e um código temporário no configurador; o token do bot vem do ambiente de execução. O número de telefone do cliente não é necessário. **Atual, sem teste com bot real nesta versão.**

Quando há caso e Telegram ativo, o grupo recebe um **pré-alerta** informando que o clipe será concluído. Depois, o MP4 é enviado como **arquivo** se tiver até **8 MB**, limite interno atual do VIGIL.AI. Acima disso, o grupo recebe uma mensagem para consultar o arquivo no **painel local da instalação**. Se o envio falhar por rede, a fila persiste e tenta novamente. Uma entrega pode se repetir se o Telegram recebeu a mensagem mas a confirmação se perdeu. **Atual, a validar com Telegram real.**

O bot **não recebe votos ou cliques de classificação** hoje. Botões “Possível furto / Alarme falso / Inconclusivo”, identificação de quem respondeu e sincronização dessa escolha com o painel são **propostos**. A confirmação humana nunca deve ser apresentada como decisão automática do modelo. Consulta ao vivo por meio do alerta fica **fora deste primeiro piloto**. **Proposto.**

## 9. O que ocorre com falhas e reinícios

- **Câmera cai:** o vídeo daquela fonte fica indisponível; outras câmeras podem continuar. Há reconexão progressiva e estados visíveis. Falta de imagem na saída não vira um fato de saída. **Atual.**
- **Câmera volta:** a fonte tenta retomar o processamento; rastros locais da conexão anterior são descartados para reduzir associações incorretas. **Atual.**
- **Programa principal fecha:** nenhuma ocorrência nova é detectada enquanto ele estiver parado. Abrir apenas o painel não executa análise. A instalação Windows atual abre painel e núcleo juntos. **Atual.**
- **Processo reinicia:** configuração, casos pendentes e fila Telegram são arquivos persistentes; há tentativa de remontar evidência quando os segmentos originais existem. Uma falha de energia pode deixar lacunas. **Atual, a validar com desligamentos reais.**
- **Nuvem:** processamento, ingestão de vídeo, armazenamento, autenticação e reinício por infraestrutura ainda **não estão implantados**. O pacote Alpha 0.3.2 executa localmente. **Pendente.**

## 10. Cenários para validar as regras

Os resultados abaixo descrevem o **comportamento esperado se as detecções e associações ocorrerem como o código supõe**. Não são promessa de acerto visual em uma câmera real.

| Cena | Resultado esperado hoje |
| --- | --- |
| Pessoa entra, olha produtos e sai sem item detectado/associado. | Evento comum de área, conforme classes selecionadas; **sem caso de possível ocorrência**. |
| Pessoa pega item detectável, devolve ao local de origem e sai. | Hipótese de devolução; **sem caso por esse item**. |
| Pessoa pega item detectável, deixa-o visível em outro lugar e sai. | Item deixado para trás; **sem caso por esse item**. |
| Pessoa leva item detectável diretamente à saída sem Totem observado. | **Caso para revisão**, desde que a saída seja observada e o vínculo item–pessoa permaneça. |
| Pessoa leva item detectável ao Totem por menos de 15 s e sai com ele. | **Caso para revisão** por tempo observado curto; não significa pagamento negado. |
| Pessoa leva item ao Totem por 20 s e sai, sem indício de ocultação. | **Sem caso pela regra atual**; pagamento continua desconhecido. |
| Pessoa A pega item, passa para B, e B sai sem Totem observado. | Caso relacionado a B na saída, com A e B nos participantes, **se a transferência for reconhecida**. |
| Pessoa pega outro item no próprio Totem e sai logo depois. | O item novo tem tempo próprio de Totem; pode gerar **um caso** mesmo que o item anterior tenha tempo suficiente. |
| Pessoa perde um item de vista perto de mochila, fica tempo suficiente no Totem e sai. | **Caso para revisão** se a possível ocultação for registrada. |
| Câmera da Saída cai enquanto uma pessoa desaparece da imagem. | **Não concluir saída** apenas pela perda da imagem. |
| Cliente pega produto pequeno não reconhecido pelo modelo e sai. | Pode haver **nenhum caso**; é uma limitação crítica para medir no piloto. |

## 11. Decisões para a reunião dos sócios

Marquem uma opção por questão e registrem comentários. Essas escolhas **não mudam automaticamente a Alpha 0.3.2**.

1. **Promessa do piloto:** [ ] encontrar *possíveis ocorrências* para revisão humana; [ ] outro objetivo: ________.
2. **Loja e câmeras:** qual comércio, quantas fontes e quais modelos reais serão usados? ________.
3. **Cobertura mínima antes de ativar casos:** [ ] exigir Produtos + Totem + Saída; [ ] permitir casos sem Totem; [ ] outra regra: ________.
4. **Produtos prioritários:** quais mercadorias a primeira loja precisa detectar? O modelo genérico atual as reconhece de fato? ________.
5. **Totem:** manter 15 segundos como hipótese inicial? [ ] sim; [ ] ajustar para ________. A permanência no Totem sem transação pode deixar um furto passar despercebido; qual política desejada? ________.
6. **Múltiplas pessoas e câmeras:** em associação incerta, [x] criar caso marcado como incerto para revisão; [x] não alertar; [ ] outra política: ________. *Decidido em 07/12/2026:* o caso fica no máximo em **Atenção**, no painel com clipe e sem aviso no Telegram por padrão (o envio de Atenção pode ser ativado). Ver `SECAO-4-AUTOATENDIMENTO.md`.
7. **Evidência:** o clipe de 30 segundos em torno da saída é suficiente para revisão? [ ] sim; [ ] aumentar/reduzir para ________; [ ] guardar contexto adicional só para alguns casos.
8. **Telegram:** [ ] manter pré-alerta + arquivo e revisão no painel; [ ] implementar botões de classificação; [ ] outro fluxo: ________.
9. **Falso alarme e histórico:** quem pode classificar, corrigir uma classificação e consultar vídeos? ________.
10. **Retenção e acesso:** por quantos dias guardar casos, clipes comuns e dados de treinamento? Quem pode baixá-los? ________.
11. **Implantação do primeiro piloto:** [ ] máquina local; [ ] nuvem após implementar ingestão e segurança; [ ] outro: ________.
12. **Modelo comercial futuro:** cobrar por [ ] câmera/canal cadastrado; [ ] câmera ativa; [ ] pacote de câmeras; [ ] outro: ________. O limite de plano ainda não existe no código.
13. **Critérios de aceitação:** taxa máxima de alertas falsos, ocorrências perdidas e tempo até o clipe disponível: ________.

## 12. Critério para dizer que estamos alinhados

Antes de prometer um piloto a um cliente, os sócios devem aprovar **o que gera caso**, **o que não gera**, **o significado de “possível furto”**, **a cobertura das câmeras**, **o conteúdo da evidência** e **quem faz a revisão**. Depois, cenas encenadas e períodos normais da loja devem medir acertos, perdas e falsos alertas. A ausência de alerta não é prova de que nada ocorreu. **Critério proposto para a validação.**

### Referências internas para conferir o comportamento atual

- [Motor de interação](../../events/interactions.py), [regra de caso](../../events/visit_rules.py) e [observação da saída](../../events/exit_watcher.py).
- [Associação entre câmeras](../../tracking/visits.py), [gravação do caso](../../recording/cases.py), [revisão humana](../../recording/review.py) e [Telegram](../../integrations/telegram.py).
- [Manual da Alpha 0.3.2](../cliente/LEIA-ME.txt), [pendências do piloto](../desenvolvimento/PILOTO.md) e [RTMP](../desenvolvimento/RTMP.md).
