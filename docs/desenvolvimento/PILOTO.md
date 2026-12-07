# Pendências para um piloto real

Este documento guarda os pontos discutidos para o primeiro piloto em minimercado autônomo, sem atendente. Eles são critérios de validação, não funcionalidades declaradas como prontas.

## Fluxo de negócio

- Configurar áreas de Produtos, Totem e Saída nas câmeras que de fato cobrem esses lugares; registrar trechos sem cobertura e impedimentos físicos de visão.
- Validar em gravações reais se pessoa, item genérico, retirada, transferência, devolução, possível ocultação e saída são reconhecidos nas condições do estabelecimento. O modelo atual não identifica SKU, pagamento ou furto com certeza.
- Associar a mesma visita entre câmeras, marcando incerteza quando roupa, luz, ângulo ou oclusão impedem a associação; não fundir pessoas apenas por proximidade de tempo.
- Guardar um clipe curto ao redor da saída que gerou o caso, com 15 segundos antes e 15 depois por padrão; registrar a sequência mais longa dos fatos no JSON. Validar se a redução de resolução ainda permite revisar os itens reais da loja. Não apresentar o clipe como gravação integral da visita.
- Submeter somente casos que atingirem os critérios de suspeita à revisão humana. Registrar falso positivo, inconclusivo e confirmação informada pelo operador para medir desempenho; essa classificação não treina a IA automaticamente.
- Verificar com clientes se a entrega de pré-alerta, evidência e revisão no painel atende o tempo de resposta esperado. Consulta ao vivo fica fora deste primeiro piloto.
- Validar com bot real o modo compartilhado: cada instalação provisionada recebe um link próprio para vincular seu grupo privado; testar aviso, clipe, resposta, perda de internet e troca de grupo. O hub multicliente está implementado no código, mas ainda precisa de implantação e validação em ambiente real. O modo legado de bot exclusivo por instalação permanece disponível.

## Software e operação

- Escolher a implantação (máquina local ou nuvem) e documentar como as câmeras entregam vídeo. O pacote Windows já inclui a ingestão RTMP local; validar conectividade e compatibilidade com os modelos reais. Na nuvem ainda são necessários endereço público, roteamento e transporte protegido.
- Medir carga de CPU, memória, armazenamento, largura de banda, tempo de inferência e custo para o número de câmeras do piloto antes de definir limites comerciais.
  O núcleo já registra CPU, memória, análises por segundo e tempo de análise por câmera, o histórico de quedas de câmera e o tempo entre a saída e a entrega no Telegram em `logs\metricas\` (ver "Métricas do piloto" no README). Armazenamento, largura de banda e custo ainda são medidos à parte.
- Exercitar quedas de uma câmera, quedas simultâneas, reinício da máquina e retorno da rede; confirmar estados, reconexão, preservação de configurações e integridade das evidências.
- Medir saúde do processo, atraso do stream, fila de alertas e espaço em disco. Validar a [política de retenção](../negocio/SECAO-8-RETENCAO.md) com o volume de gravação da loja, incluindo a limpeza após reinício e o bloqueio de envios que venceram durante uma queda de rede.
- Validar autenticação e acesso ao painel, armazenamento de credenciais, publicação RTMP protegida quando houver internet, acesso às evidências e política de privacidade antes de instalar em cliente.
- Criar um protocolo de teste com câmeras, cenas encenadas e casos negativos, com critérios de aceitação mensuráveis para alarmes falsos, ocorrências perdidas e tempo até receber a evidência.
