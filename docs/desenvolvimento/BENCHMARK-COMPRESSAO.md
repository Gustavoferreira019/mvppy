# Benchmark independente de compressão de vídeo

Este teste é independente do gravador do VIGIL.AI. Ele compara o mesmo vídeo de
30 segundos em diferentes codificações, preservando resolução, FPS, número de
quadros e duração. Os arquivos de saída ficam em `state/compression-benchmark/`,
fora do Git.

## Como executar

É necessário ter FFmpeg no `PATH`, indicar `--ffmpeg`, ou dispor de
`state/ffmpeg.exe` no ambiente local.

```powershell
.\venv\Scripts\python.exe scripts\benchmark_video_compression.py --input "C:\caminho\clip.mp4"
```

O script repete os quadros codificados se a entrada tiver menos de 30 segundos;
isso permite comparar um trecho curto sem inventar imagens novas. O `baseline.mp4`
é formado por cópia do stream, sem nova codificação. Cada variante é comparada
contra esse baseline por SSIM e PSNR dos quadros decodificados. `report.md` e
`report.json` contêm os resultados e caminhos dos arquivos para revisão visual.

## Medição inicial neste projeto

Entrada: um clipe antigo de câmera presente em `events/clips/cam/`, com
640 × 480, 20 fps e 12,55 s. O script o repetiu para formar 30 s. O baseline
resultante tem 600 quadros e 6,36 MiB. Trata-se de imagem escura e já comprimida
em `mp4v`; **não representa o resultado de uma câmera 1080p/30 fps**.

| Codificação | Tamanho | Redução contra 6,36 MiB | SSIM |
|---|---:|---:|---:|
| H.264 sem perda de pixels | 55,67 MiB | −775,1% | 1,000000 |
| H.264 CRF 18 | 6,99 MiB | −9,9% | 0,988323 |
| H.264 CRF 20 | 5,51 MiB | 13,5% | 0,985213 |
| H.264 CRF 22 | 4,18 MiB | 34,2% | 0,982149 |
| H.264 CRF 24 | 3,06 MiB | 52,0% | 0,978522 |
| H.264 CRF 26 | 1,92 MiB | 69,8% | 0,973427 |
| HEVC CRF 20 | 3,66 MiB | 42,5% | 0,982182 |
| HEVC CRF 22 | 2,42 MiB | 62,0% | 0,978199 |
| HEVC CRF 24 | 1,51 MiB | 76,3% | 0,974327 |

**Conclusão restrita a esta amostra:** redução grande é possível, mas não foi
obtida sem perda de pixels. SSIM próximo de 1 não prova que uma mão, etiqueta ou
item pequeno permaneceu legível. Antes de entregar uma build, repetir com clipes
reais em 1080p/20, 25 e 30 fps, incluindo pouca luz e movimento, e comparar
lado a lado os detalhes relevantes. Medir também tempo de codificação, CPU e
compatibilidade de reprodução no celular. O benchmark não decide sozinho o
codec ou o CRF do produto.

O benchmark acima usa `-preset medium`; o gravador integrado usa `veryfast`
para reduzir carga de CPU. Em uma passagem de 600 quadros pela implementação
atual, a saída H.264 ficou em 5.502.241 bytes (17,5% menor que o baseline de
6.671.075 bytes), com 20 fps, 640×480 e SSIM 0,982958. Esses números são
específicos dessa amostra e não medem seis fluxos simultâneos.

Referências: [FFmpeg stream copy](https://ffmpeg.org/ffmpeg.html#Streamcopy) e
[opções de codificação H.264/HEVC](https://ffmpeg.org/ffmpeg-codecs.html).
