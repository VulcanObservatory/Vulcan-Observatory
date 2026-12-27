# Malha de fontes da região (13 cidades + raio de 150 km)

O que o Observatório já lê, o que dá para ler e o que ainda não dá. Cada linha foi testada
neste repositório: "no coletor" quer dizer que existe código rodando; "verificado" quer dizer
que a URL respondeu e o formato é legível; "sem via" quer dizer que a página não respondeu ou
não tem formato aberto.

## 1. Barragens

| Fonte | URL | Formato | Frequência | Situação |
| --- | --- | --- | --- | --- |
| ANM/SIGBM (barragens de mineração) | https://dadosabertos.anm.gov.br/SIGBM/Barragens.csv | CSV, 124 colunas | diária | **no coletor** (`collect-dam-registry.mjs`) |
| MPMG, Desativando Bombas-relógio | https://barragens.mpmg.mp.br | HTML por barragem (foto, volume, cronograma, % ) | trimestral | **no coletor** (enriquece as ARB; foto das urgentes) |
| FEAM/SEMAD-MG, inventário estadual | via https://controlepopular.com.br/ambiental/barragens/municipio/3151800 (reproduz o inventário) | HTML | anual (base 2024) | **curadoria datada** em `scripts/sources/dams-extra.json` |
| SNISB/ANA, cadastro nacional | https://www.snisb.gov.br | consulta web (JS) | contínua | **curadoria datada**; a consulta não abre para leitura automática |
| DME Poços, níveis semanais | https://www.dmepc.com.br/images/arquivos/reservatorios/Monitoramento_Reservatorios_2026.pdf | PDF | semanal (segunda) | **no coletor** (Bortolan e Cipó) |
| Sigibar (SISEMA-MG) | https://sigibar.meioambiente.mg.gov.br | — | — | sem via (não respondeu) |
| Prefeitura de Poços, plano contingencial e ofício das 12 barragens com PAE | https://siave.pocosdecaldas.mg.leg.br/arquivo?Id=295304 e ?Id=324859 | PDF | eventual | depois (documento, não série) |

O caso que abriu a conversa: o SIGBM só tem barragem de **mineração**. As 9 ARB da Alcoa, as
3 da DME e a Campo do Meio (Curimbaba) estão no cadastro estadual/nacional — por isso o
registro precisa das três fontes.

## 2. Água e reservatórios

| Fonte | URL | Formato | Situação |
| --- | --- | --- | --- |
| ONS, níveis dos reservatórios | https://www.ons.org.br/paginas/energia-agora/reservatorios | página com série diária | verificado; depois (Furnas e o sistema do Grande estão no raio) |
| ANA/HidroWeb | https://www.ana.gov.br (serviço mudou de endereço) | API com token | endereço antigo dá 404; depois |
| IGAM | http://www.igam.mg.gov.br | portal, séries em planilha | verificado; depois |
| CEMIG | https://www.cemig.com.br | portal | verificado; depois |
| DAEE-SP | https://www.daee.sp.gov.br | — | sem via (não respondeu) |
| DME Poços | ver tabela 1 | PDF semanal | **no coletor** |

## 3. Clima e desastre

| Fonte | Situação |
| --- | --- |
| INMET (avisos) | **no coletor** (`collect-alerts.mjs`) |
| CEMADEN | **no coletor** (junto com os avisos) |
| Defesa Civil MG (http://www.defesacivil.mg.gov.br) | verificado; depois |
| CPRM/SGB (https://www.cprm.gov.br) | verificado; depois (risco geológico) |
| Defesas Civis municipais das 13 cidades | depois (cada uma publica de um jeito) |

## 4. Ambiente e licenciamento

| Fonte | Situação |
| --- | --- |
| SEMAD/COPAM/SUPRAM (processos do licenciamento) | o gerador já reconhece o órgão na manchete; falta coletar o andamento do processo |
| IBAMA | depois |
| ICMBio, CAR | depois |

## 5. Mineração e radioativo

| Fonte | Situação |
| --- | --- |
| ANM/SIGMINE (dados abertos) | https://dadosabertos.anm.gov.br/SIGMINE/ verificado; depois |
| INB, CNEN, LAPOC, ANSN | **no coletor** (`collect-institucional.mjs`) |

## 6. Justiça e controle

| Fonte | Situação |
| --- | --- |
| TJMG, TCEMG, MPMG, MPF | **no gerador**: `primary_official` reconhece o órgão na manchete e cita o portal oficial |
| MPMG por RSS | pendente de decisão do dono |

## 7. Municipal

| Fonte | Situação |
| --- | --- |
| Prefeituras e câmaras (parcial) | **no coletor** (`collect-news.mjs`, `entities.json`) |
| Diários oficiais das 13 | depois |
| Consórcios (CIRVA, AMSULP, CODEVA) | depois |

## Regra de ouro

Toda barragem e todo número no registro carrega a fonte e a data. Quando a fonte não tem formato
aberto, o dado entra por curadoria datada (`scripts/sources/dams-extra.json`, campo `as_of` e
`source` em cada registro) — nunca por número solto.
