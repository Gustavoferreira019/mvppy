# Seção 4 — casos no autoatendimento

Este documento registra a implementação da parte **visual** da Seção 4 da proposta v0.4. A proposta original está no PDF de visão do produto; aqui fica a distinção entre regra implementada e regra em espera. Nenhum resultado automático confirma pagamento ou furto.

## Critério de abertura

O motor mantém uma associação provisória entre pessoa e item. Só abre um caso quando a pessoa é observada na área de Saída com o item ainda associado e ocorre ao menos um dos indícios abaixo. Retorno do item, item deixado na loja ou saída sem item associado não abrem caso. A saída é confirmada após três segundos sem ver a pessoa novamente, desde que a câmera de saída continue conectada.

| Indício visual | Código | Nível |
|---|---|---|
| Item associado e pessoa não foi observada no Totem | `totem_nao_observado` | **Revisar** |
| Item associado e possível ocultação | `possivel_ocultacao` | **Revisar** |
| Item associado e tempo observado no Totem abaixo do mínimo | `tempo_no_totem_curto` | **Atenção** |
| Associação pessoa–item ou entre câmeras incerta | `associacao_incerta` | **Atenção** |
| Mão levada à mochila/bolsa perto da área Produtos, seguida de passagem pelo Totem | `mao_na_bolsa` | **Atenção** |
| Mão levada à mochila/bolsa perto da área Produtos, sem passagem pelo Totem | `mao_na_bolsa` + `totem_nao_observado` | **Revisar** |

**Mão na mochila/bolsa (seção 10):** como o detector genérico não reconhece a maioria dos produtos, o gesto conta como um "item não identificado" da pessoa. O punho precisa ficar dentro da caixa de uma mochila, bolsa ou mala próxima em pelo menos 2 análises em 10 segundos, com a pessoa na área Produtos no último minuto. O gesto feito depois de tempo suficiente no Totem é tratado como guardar as compras e não abre caso. Diferente de `possivel_ocultacao` (item visto que some perto da bolsa), o gesto sozinho é um indício mais fraco: em vídeos encenados, marcou cerca de 55% dos furtos e 12% dos vídeos normais. Por isso fica em Atenção quando a pessoa passa pelo Totem. *Decidido em 09/12/2026:* manter o motivo próprio `mao_na_bolsa`, em vez do `possivel_ocultacao` da proposta v0.4, e o nível Atenção com passagem pelo Totem, em vez de sempre Revisar. Motivos: o gesto também é o de pegar celular ou carteira para pagar, e Revisar notificaria o dono nesses casos; separado de `possivel_ocultacao`, o piloto mede o acerto de cada sinal. Rever depois do piloto com as classificações das revisões. Pendente de aprovação dos sócios.

Se um caso reúne indícios de ambos os níveis, prevalece **Revisar**, exceto quando a associação do item é incerta. Nesse caso o item fica no máximo em **Atenção**, mesmo com `totem_nao_observado` ou `possivel_ocultacao`, conforme a seção 10 da proposta v0.4: a causa mais comum é um grupo em que uma pessoa paga por todos, e um alerta **Revisar** poderia apontar a pessoa errada. Se outro item do mesmo caso tiver indício de **Revisar** com associação segura, o caso continua **Revisar**. Se o tempo no Totem é suficiente, não há possível ocultação e a associação não é incerta, não há caso. Isso significa somente que os indícios visuais configurados não foram atingidos; o sistema não sabe se a venda ocorreu.

## Destino e evidência

**Revisar:** salva o caso e o clipe no painel de Ocorrências; com Telegram vinculado e fora do horário silencioso, envia aviso e depois o clipe. **Atenção:** também salva o caso e o clipe no painel, mas não notifica o grupo por padrão. Na aba Telegram, o instalador pode ativar o envio de Atenção conforme a preferência da loja. O horário silencioso é opcional e, quando ativo, suprime as mensagens de novos casos durante a janela configurada; os casos continuam no painel e não são enviados retroativamente. Avisos técnicos de câmera offline continuam independentes dessa preferência.

O clipe mantém o intervalo configurado ao redor da saída observada, 30 segundos por padrão. `caso.json` guarda `severity`, indícios, fatos, participantes e a decisão de envio (`notification_intent`). Essa decisão é congelada quando o caso abre para não mudar após reinício ou edição das preferências. Casos antigos sem `severity` são tratados como **Revisar** para preservar o comportamento anterior.

## Parâmetros

`pilot.minimum_checkout_seconds` tem padrão de 15 segundos. `pilot.exit_absence_seconds` tem padrão de 3 segundos. Ambos são parâmetros técnicos do YAML; o primeiro já existia e o segundo passa a ser configurável. Na aba Telegram, `pilot.telegram.notify_attention` começa desligado e `quiet_hours_start` / `quiet_hours_end` vazios mantêm notificações 24 horas. O horário usa a hora local do computador que executa o núcleo; é preciso informar início e fim distintos no formato `HH:MM`.

## Em espera: dados de venda do Totem

A integração com vendas permanece fora desta etapa. Ela será necessária para procurar venda na janela de correspondência, identificar `sem_venda_na_janela`, `totem_sem_venda`, `quantidade_divergente` e `venda_compartilhada`, ou reconhecer venda compatível. A regra `integracao_indisponivel` também só fará sentido quando existir uma integração a observar. Comparar *qual produto* foi pago com *qual produto* foi levado depende ainda de reconhecimento confiável de produtos específicos. Esses motivos não devem ser exibidos como se estivessem ativos hoje.

## Limite da interpretação

O contador de tempo no Totem mede apenas presença visual contínua com o item associado. Ele não lê a tela, transação ou comprovante. Ocultação e associação entre câmeras são hipóteses visuais sujeitas a oclusão e erro. O rótulo **Atenção** ou **Revisar** prioriza a revisão humana; não é uma sentença sobre a conduta da pessoa.
