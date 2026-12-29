-- =====================================================================================
-- 060: fila privada de rascunhos de post (contrato do Tupã via main, 27/12/2026 15:42).
--
-- Regra: rascunho não aprovado não vai para o repositório público nem é servido em vulcao.org.
-- Os metadados moram aqui, acessíveis só por service_role e pela API do admin (sessão de
-- administrador). As imagens moram no prefixo privado social-drafts/<id>/ do R2, sem domínio
-- público, sem r2.dev, sem CORS aberto. Ao publicar, a capa é copiada para o caminho público
-- de mídia do site e só então passa a existir publicamente.
--
-- Migração aditiva: cria o que falta, não altera nem remove nada existente.
-- =====================================================================================

create table if not exists public.vulcan_social_drafts (
  id            text primary key,              -- 2026-12-27-barragens-barragens-em-caldas-efec5f
  event_key     text not null,                 -- inmet-56876-grande-perigo
  worker        text not null,                 -- avisos | barragens | noticias | boletim | jornal | instagram
  category      text not null,                 -- onda-de-calor | baixa-umidade | boletim-anm | mp | tce | justica | licenciamento
  title_pt      text not null,
  title_en      text,
  caption_pt    text not null,
  caption_en    text,
  slug          text not null,
  images        jsonb not null default '[]'::jsonb,   -- [{src, alt_pt, page}]
  sources       jsonb not null default '[]'::jsonb,   -- [{name, url, collected_at}]
  state         text not null default 'ready',        -- ready | failed | posted | discarded
  error         text,
  generated_at  timestamptz not null,
  posted_at     timestamptz,
  posted_url    text,
  posted_by     text,
  channels      jsonb not null default '[]'::jsonb,   -- [{channel:'site'|'instagram'|'rede', url, at, by}]
  constraint vulcan_social_drafts_state_check
    check (state in ('ready', 'failed', 'posted', 'discarded'))
);

-- event_key único é o que impede post repetido mesmo se o gerador rodar duas vezes no dia.
create unique index if not exists vulcan_social_drafts_event_key_key
  on public.vulcan_social_drafts (event_key);

create index if not exists vulcan_social_drafts_state_generated_idx
  on public.vulcan_social_drafts (state, generated_at desc);

comment on table public.vulcan_social_drafts is
  'Fila privada de rascunhos de post. Nada aqui é público: só service_role e a API do admin leem.';
comment on column public.vulcan_social_drafts.images is
  'Páginas do carrossel. src é a chave privada no R2 (social-drafts/<id>/page-N.png) até a publicação.';
comment on column public.vulcan_social_drafts.channels is
  'Canais em que o post saiu, com url e quem marcou. Canal rede fica vazio até a Rede nova existir.';

-- Tranca a tabela: ninguém além de service_role (que ignora RLS) e do admin autenticado pela API.
alter table public.vulcan_social_drafts enable row level security;

do $$
begin
  -- sem políticas para anon/authenticated: a tabela não é legível nem gravável pelo público.
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'vulcan_social_drafts'
  ) then
    null;  -- nada a criar: a ausência de política é o cadeado, junto com os revokes abaixo.
  end if;
end $$;

revoke all on public.vulcan_social_drafts from anon;
revoke all on public.vulcan_social_drafts from authenticated;
grant select, insert, update, delete on public.vulcan_social_drafts to service_role;
