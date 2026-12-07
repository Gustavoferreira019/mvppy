# Seção 8 — Retenção de gravações

| Registro | Prazo para novas gravações |
|---|---|
| Buffer temporário da câmera | Até 15 minutos |
| Clipe comum de área | 7 dias após o fim da gravação |
| Ocorrência | 30 dias após o evento |
| Alarme falso | O primeiro prazo que vencer entre 7 dias após a revisão e 30 dias após o evento |
| Ocorrência preservada manualmente | Até 90 dias após o evento |

O painel mostra quando a ocorrência vence. A partir do vencimento, o painel bloqueia download, exportação, preservação e revisão, e a fila deixa de liberar ou iniciar envios do caso mesmo que a limpeza física ainda não tenha rodado. O núcleo limpa o acervo ao iniciar e nas manutenções seguintes, cancela envios locais nas duas filas e remove o clipe, a imagem da retirada, os segmentos e os metadados do caso. Uma transmissão já iniciada pode terminar.

ZIPs baixados, gravações do DVR/NVR e mensagens já entregues ao Telegram têm gestão separada. O Hub não guarda os vídeos em disco. Ele limpa os metadados centrais de entregas de casos em até 90 dias a partir do envio, os de mensagens operacionais em 7 dias e os pedidos de clipes em 24 horas, nas rotinas de limpeza enquanto estiver em execução.

## Migração do acervo

As gravações novas adotam a política automaticamente. As anteriores conservam a política legada até aplicação explícita no diretório de gravações. Na raiz do projeto, use:

```powershell
.\venv\Scripts\python.exe -m scripts.retention_migration
```

A prévia informa quantos registros terão prazo reduzido, quantos já estariam vencidos e o tamanho dos arquivos vencidos. O tamanho é lógico e pode diferir do espaço recuperado por causa de arquivos com vínculos físicos compartilhados. Exporte as evidências que precisar manter e execute com `--apply`. A aplicação exige digitar `APLICAR`. Em instalações com outro arquivo de configuração, indique `--config <caminho-do-yaml>`.

Os procedimentos de aviso de monitoramento, compartilhamento, atendimento a pedidos sobre imagens e validação jurídica do piloto ficam em definição. O treinamento com imagens reais permanece adiado.
