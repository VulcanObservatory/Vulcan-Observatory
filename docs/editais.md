# Painel de editais

`/editais` e `/oportunidades` são independentes. Editais usa a projeção pública em `data/editais/fontes-oficiais.json`; vagas, oficinas e oportunidades da Rede continuam no endpoint existente. A base inicial foi conferida nas páginas e regulamentos dos concedentes. Não é uma cópia da tabela protegida de editais do EG-Maps.

## Campos públicos

Cada registro exige título, órgão, URL HTTPS oficial, data de verificação em `AAAA-MM-DD`, modalidade e abrangência. Use `estado` e `municipio` quando aplicáveis. O recorte Território usa os municípios do Observatório; municípios próximos cadastrados fora desse conjunto aparecem no Entorno. Datas de abertura e prazo aceitam dia civil de Brasília ou data e hora ISO com fuso explícito. Não invente datas ausentes. Em `valor`, mantenha moeda e unidade (projeto, bolsa, total do edital, meta ou outra unidade informada) e a condição do regulamento. Campos internos, dados de usuário, credenciais, texto bruto e registros sem fonte não fazem parte do catálogo.

O painel calcula a situação: prazo vencido vai para o histórico; sem data suficiente, com indicação de suspensão ou com conferência anterior a 14 dias, a situação é "A conferir". Fluxo contínuo exige indicação explícita na modalidade. Um prazo sem data de abertura não é tratado como inscrições abertas. Datas sem horário não inventam hora de protocolo na ficha; confirme o horário e os dias úteis na fonte oficial.

## Revisão e atualização

1. Use as descobertas dos scrapers como candidatas, após os gates da origem; confirme na fonte oficial título, escopo, modalidade, vigência, retificações e unidade do valor.
2. Projete somente os campos acima e publique por PR. Antes do merge, os testes validam datas, fontes, deduplicação e a projeção.
3. A rotina diária de auditoria consulta uma vez cada URL já revisada, informa retorno HTTP e sinaliza destinos que precisam de conferência. Não grava no repositório, não avança a data de verificação e não declara inscrições abertas apenas porque o link respondeu.

A ingestão automática de novas descobertas depende de uma saída pública sanitizada e validada do EG-Maps. Um artefato rejeitado pelo gate, o endpoint autenticado e a tabela de origem não são fontes públicas do painel. Não habilite acesso público a nenhuma delas para alimentar esta rota.
