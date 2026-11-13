# Modelos do VIGIL.AI

`person-reidentification-retail-0287.xml` e `.bin` foram obtidos das URLs FP32 de 2023.0 publicadas no [manifesto oficial do Open Model Zoo](https://github.com/openvinotoolkit/open_model_zoo/blob/master/models/intel/person-reidentification-retail-0287/model.yml). O arquivo `LICENSE-open-model-zoo.txt` contém a licença do repositório de origem.

Hashes SHA-512 dos arquivos efetivamente servidos em 2026-11-04:

| Arquivo | SHA-512 |
| --- | --- |
| `.xml` | `fc0af573d40c69c4d8258b9fb7aa9d86749186eeb2cebbceff1786a9dcfc571aace79f960114213cf8057142833b2c23c4369a7a0b7361253c4a27c078a71` |
| `.bin` | `2658b32a17a6fd5644304305e0d68b61f0e901778552c76b2e3ca3aa099dfcaa9bcce03d6bf205455a589ceb7f6d46ea0ea2fb760cccc1d0130fce041818ccb6` |

Esses arquivos têm exatamente os tamanhos anunciados no manifesto e foram conferidos por uma segunda transferência da mesma origem oficial. Os hashes SHA-512, porém, **não coincidem com os valores publicados no manifesto**. O modelo abre e produz vetores válidos com OpenVINO. Antes de distribuir comercialmente, é necessário resolver a divergência de integridade e confirmar os direitos de redistribuição dos pesos. A [discussão pública do projeto](https://github.com/openvinotoolkit/open_model_zoo/issues/4045) confirma a licença do repositório, mas ainda não esclarece totalmente a procedência dos dados de treinamento.

O detector `yolov8n.pt` usa Ultralytics. A licença para produto comercial proprietário também deve ser definida antes de uma distribuição comercial.
