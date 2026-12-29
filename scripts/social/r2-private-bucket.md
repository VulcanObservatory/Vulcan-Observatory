# Bucket privado da fila de rascunhos

O rascunho não aprovado não pode existir em nenhum lugar público. Por isso a fila usa um bucket
próprio do R2, sem domínio, sem `r2.dev` e sem CORS aberto — e não um prefixo dentro do bucket do
site, que é servido publicamente por `media.vulcao.org` e tornaria qualquer prefixo público.

## Criar (uma vez, na conta Cloudflare do Observatório)

```bash
wrangler r2 bucket create vulcao-social-drafts
# nada de: custom domain, r2.dev public access, CORS
```

Conferir que não existe rota pública:

```bash
wrangler r2 bucket list                 # vulcao-social-drafts aparece sem domínio
# no painel: R2 > vulcao-social-drafts > Settings > Public access = Disabled
```

## Segredos

No repositório (Settings > Secrets):

| segredo | para que serve |
| --- | --- |
| `R2_DRAFTS_BUCKET` | `vulcao-social-drafts` |
| `R2_ACCOUNT_ID` | já existe, usado pelo r2-sync |
| `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` | já existem; a chave precisa de escrita no bucket novo |
| `SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY` | já existem para a API; usados só se o endpoint interno não estiver no ar |
| `SOCIAL_DRAFTS_API_URL` / `SOCIAL_DRAFTS_TOKEN` | caminho preferido: endpoint interno do admin |

O script recusa gravar se `R2_DRAFTS_BUCKET` for igual a `R2_BUCKET`, a menos que
`ALLOW_SHARED_BUCKET=1` seja passado de propósito.

## Caminho das imagens

```
s3://vulcao-social-drafts/social-drafts/<id>/page-1.png
s3://vulcao-social-drafts/social-drafts/<id>/page-2.png
```

A API do admin lê com sessão e devolve URL assinada de validade curta. Ao publicar, a capa é
copiada para o caminho público de mídia do site e só então passa a existir publicamente.

## Ciclo

1. O gerador escreve `social-drafts/` no runner (artifact do workflow, como hoje).
2. `node scripts/social/drafts-queue.mjs --push` monta as linhas de `vulcan_social_drafts`
   (upsert por `event_key`, então rodar duas vezes no dia não duplica) e sobe as páginas no
   bucket privado.
3. O painel lê `GET /admin/social-drafts?state=ready`, mostra as páginas por URL assinada e
   publica só com o clique de um admin.
