# Codificação H.264 e distribuição

O gravador de desenvolvimento usa `imageio-ffmpeg==0.8.1` como localizador de
um executável FFmpeg. O executável Windows incluído nesse wheel anuncia
`--enable-gpl --enable-version3` e `--enable-libx264`. O wrapper Python tem
licença BSD-2-Clause; o executável e seus componentes têm termos próprios.

O build do núcleo coleta esse executável para que os clipes H.264 funcionem
no pacote instalado. Antes de distribuir comercialmente uma build com ele,
verificar os avisos e textos de licença exigidos, o código-fonte correspondente
à versão distribuída e a relação entre o executável GPL e o aplicativo.
Essa conferência de distribuição **ainda não foi concluída**. A documentação
oficial do FFmpeg é a referência: <https://ffmpeg.org/legal.html>.

O gravador executa FFmpeg como processo separado; não usa bibliotecas FFmpeg
linkadas diretamente ao processo Python. Isto descreve a arquitetura técnica,
sem concluir o tratamento jurídico da distribuição.

## Estado técnico

- Buffer de cada câmera: até 15 minutos, segmentos H.264 de até 10 segundos.
- Incidente comum por área: apenas `original.mp4` H.264 e metadados.
- Caso para revisão: `evidencia.mp4` H.264 e segmentos originais preservados
  para remontagem e exportação. O envio ao Telegram usa esse mesmo arquivo.
- Codificação: x264 `-crf 20 -preset veryfast`, com dimensões/FPS recebidos.
  Quadros passam por JPEG no leitor antes do codificador; não há passagem
  direta dos pacotes comprimidos RTSP/RTMP.

Uma amostra local antiga de 30 segundos, 640×480 a 20 fps, teve 6.671.075
bytes em `mp4v` e 5.502.241 bytes com o gravador novo em H.264: redução de
17,5%. O SSIM medido contra os quadros decodificados da amostra foi 0,982958.
O teste não representa seis câmeras reais, pouca luz ou legibilidade de
produtos pequenos. Validar CPU, espaço e imagem com as fontes do piloto antes
de escolher o CRF definitivo.
