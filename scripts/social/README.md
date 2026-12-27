# Posts sociais a partir dos dados do site

`generate-posts.py` lê o que os coletores já gravam em `public/data` e monta posts 3:4
(1080x1350) para o Instagram e para a Rede do Vulcão. Nada é publicado: ele grava
rascunhos com PNG + legenda, e o dono posta.

## De onde vem cada post

| Arquivo | O que vira post |
| --- | --- |
| `public/data/alerts.json` | aviso do INMET em vigor (gravidade, janela, risco, orientação, cidades) |
| `public/data/dam-board.json` | boletim da ANM: barragens da região e nível (Emergência, Alerta) |
| `public/data/dam-registry.json` | barragens da região cruzando SIGBM/ANM + FEAM/SEMAD + SNISB + MPMG + DME, raio de 150 km, quadro do país e reservatórios |
| `public/data/entities.json` | toda notícia coletada (a do assunto do movimento primeiro, a da cidade depois) |
| `public/data/institucional.json` | notícia de INB, ANSN, CNEN, LAPOC |

O texto não é fixo: cada peça se monta com os números do dia (quantas cidades, qual
gravidade, qual janela, quantas barragens no país). O identificador do evento inclui a
gravidade e o nível, então **mudança de gravidade ou de nível gera post novo**, e o mesmo
aviso não sai duas vezes.

### Forma do `dam-registry.json`

Quem desenha o mapa da página `/barragens` usa as coordenadas que já vêm no arquivo:

| Campo | O que traz |
| --- | --- |
| `region.dams[]` | barragens dos 7 municípios daqui (16 hoje): `name`, `municipality`, `uf`, `level`, `cri`, `dpa`, `volume_m3`, `owner`, `type`, `lat`, `lon`, `geo_source`, `geo_precision`, `km` |
| `radius.dams[]` | barragens num raio de 150 km do centro de Poços de Caldas (17 hoje), mesmos campos |
| `country_alert.dams[]` | **toda** barragem do país em nível de alerta ou emergência (75 hoje), uma linha por barragem, com `lat`/`lon` — é essa lista que vira a camada "Brasil · N em alerta" |
| `country_alert.total` / `with_coordinates` / `by_level` | contagens para o cabeçalho da camada |
| `country_urgent[]` | as 4 mais graves do país, com link do MPMG |
| `reservoirs` | níveis semanais de Bortolan e Cipó (DME) |

`lat`/`lon` vêm do SIGBM/ANM (o CSV traz graus/minutos/segundos, o coletor converte para
decimal) ou, nas barragens fora do SIGBM, do OpenStreetMap. `geo_precision` diz o que a
coordenada representa: `barragem`, `reservatório` ou `planta` — as 9 ARB da Alcoa ficam na
mesma planta e compartilham o centroide, então o mapa deve agrupá-las num ponto só. Uma
barragem ainda está sem coordenada (Campo do Meio), e vem com `lat: null`.

## Fonte oficial, não o veículo

Em notícia, a fonte citada é o **órgão**, não quem repercutiu. O script reconhece o órgão
pelo nome na manchete (`primary_official`), com uma tabela em `OFFICIAL`:

| Manchete cita | Fonte no post |
| --- | --- |
| TJMG, Tribunal de Justiça | TJMG |
| TCE, Tribunal de Contas | TCEMG |
| MPMG, Ministério Público, promotoria, ação civil | MPMG |
| MPF, Justiça Federal, TRF | MPF |
| ANM, INMET, INB, CNEN, ANSN, IBAMA, SEMAD/COPAM/SUPRAM/FEAM | o próprio órgão |

O veículo que publicou a matéria entra como **via**, com link, na legenda e no pé da peça
("Fonte: TCEMG · informação oficial de 17/12/2026 · via G1"). Sem órgão reconhecido na
manchete, o post não inventa: cita o veículo e diz "publicado por". O rodapé nunca repete
o nome do órgão duas vezes.

## A direção visual

A peça é **foto primeiro**, não cartão de dados: a imagem do tema ocupa o quadro inteiro,
tratada em duotone na cor da gravidade (multiplicada sobre preto), com um degradê escuro
embaixo. O texto senta embaixo, como nos posts do Observatório:

- **masthead no topo**: marca do Observatório, filete, a palavra `BOLETIM` (ou `MANCHETE`,
  em notícia) e a data + a fonte; faixa na cor da gravidade logo abaixo;
- etiqueta da gravidade + órgão/data;
- **título grande em Anton** a cerca de 3/4 da altura, última palavra na cor de destaque;
- uma linha de apoio em serifa itálica (o risco, no INMET; o resumo, nos outros);
- **régua de dados** com três ou quatro células (vigência, anomalia, cidades, Defesa Civil);
- cidades afetadas (ou barragens) em chips;
- pé com o crédito da foto, a fonte com data e o endereço do site.

Sem assinatura de autor no cartão e sem assinatura na legenda: o post assina com a marca do
Observatório e o `Via Observatório do Vulcão` + parceiros na legenda.

A foto vem da própria matéria (`og:image` da fonte) quando existe; senão, do acervo do
site (`public/img/`). Cada foto pode trazer `pos` para escolher o enquadramento no corte
3:4. O que não entra: texto sem imagem, bloco de números solto, emoji, gradiente roxo.

## Carrossel

Um evento pode gerar mais de uma página (`build_pages()` devolve uma lista). Hoje:

- **INMET / notícia / institucional**: 1 página.
- **Barragens**: 7 páginas, com contador `1/7` no topo:
  1. capa: foto, nível da região, régua com emergência/alerta/no país e as barragens em chips;
  2. cada barragem de Caldas por dentro: empreendedor, município, tipo de estrutura, situação,
     volume, altura, CRI, DPA, DCE, PNSB e PAEBM (campos do SIGBM);
  3. as 9 barragens de resíduo de bauxita da Alcoa (altura, DPA, estabilidade, descaracterização
     pelo MPMG) e os níveis semanais dos reservatórios da DME;
  4. as 10 mais críticas num raio de 150 km de Poços de Caldas, com município e nível;
  5. as demais desse raio, com estrutura, volume e CRI;
  6. o quadro nacional (75 em alerta ou emergência, por nível, e 908 cadastradas), o que mudou
     desde o boletim anterior e a colagem com as três barragens mais urgentes do país (foto do
     MPMG ou mapa do lugar);
  7. o que cada campo quer dizer (nível, CRI, DPA, DCE, PAEBM) e onde consultar.

As siglas aparecem explicadas no lugar, na primeira vez que entram em cada página
(`CRI alta (categoria de risco)`), além da página de legenda. A malha de fontes da região,
com o que entra agora e o que fica para depois, está em `scripts/sources/region-sources.md`.

## Como rodar

```bash
python3 scripts/social/generate-posts.py --list                  # o que é publicável hoje
python3 scripts/social/generate-posts.py --date 2026-12-27       # gera os posts do dia
python3 scripts/social/generate-posts.py --only inmet,barragens  # só algumas frentes
python3 scripts/social/generate-posts.py --match tjmg --force    # refaz um post específico
python3 scripts/social/generate-posts.py --limit 0               # todos os eventos da janela
```

Saída em `social-drafts/`: um PNG por post (carrossel gera `-1`, `-2`, `-3`), a legenda em `.txt`, e `index.json` com
título, fonte, tamanho, estado do layout e a legenda. `--keep-html` guarda o HTML de cada
peça para depurar.

Precisa de Chrome (`CHROME_BIN` ou `google-chrome`), o mesmo usado pelo Jornal. O HTML
embute as fontes do site (Anton, Instrument Serif, Inter Tight), então o PNG sai igual em
qualquer máquina.

## O que já está garantido no código

- **Sem dado inventado**: só entram valores que existem nos arquivos acima; a fonte vai
  impressa no pé da peça e na legenda.
- **Sem estouro**: depois de fotografar, o Chrome mede o bloco de texto contra o pé da
  página (`data-layout`), já com as fontes carregadas; se passar, o script encolhe o
  título e, em último caso, tira o convite — nunca corta texto.
- **Sem post duplicado**: o índice guarda a chave de cada evento.
- **Volume controlado**: a rodada gera no máximo 8 posts (os de maior prioridade); `--limit 0`
  gera todos. Nada é publicado sozinho.
- **Nada postado sozinho**: a Rede só recebe com `--publish-rede` e `REDE_API_URL` +
  `REDE_TOKEN` no ambiente. Instagram é sempre manual.

## Publicação

Os rascunhos vão como artifact do workflow `social-drafts.yml` (roda depois do coletor
diário). Quando o dono aprova e posta, o link do post no Instagram pode entrar na lista
curada `public/data/instagram-posts.json`, que é a que a grade do site lê.

## Fila privada de rascunhos

Rascunho não aprovado não é público: nem no repositório, nem em vulcao.org. A partir da
migração `workers/vulcan-api/sql/060_vulcan_social_drafts.sql` os metadados vivem em
`vulcan_social_drafts` (só `service_role` e a API do admin leem) e as páginas no bucket
privado do R2, em `social-drafts/<id>/page-N.png`. Detalhes de bucket, segredos e rotas em
`scripts/social/r2-private-bucket.md`.

```bash
node scripts/social/drafts-queue.mjs --dry-run   # monta e valida, não grava
node scripts/social/drafts-queue.mjs --push      # grava (API interna ou Supabase + R2)
```

O `event_key` único é o que impede post repetido quando o gerador roda duas vezes no dia.
O modo seco recusa rascunho com legenda vazia, imagem faltando, caminho de imagem público ou
fonte sem URL, e recusa gravar num bucket que seja o mesmo do site.

## JPEG por página

Cada página sai em PNG e em JPEG (qualidade 90, 1080×1350, sRGB). O JPEG é o formato que a
publicação automática no Instagram aceita; o PNG continua sendo o arquivo de trabalho e o que
o caminho manual usa. O workflow instala o Pillow para isso. Sem Pillow, a rodada segue e só
o PNG é gerado (`--no-jpeg` desliga a conversão de propósito).
