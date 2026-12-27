// Fila privada de rascunhos de post: monta as linhas de vulcan_social_drafts a partir do
// social-drafts/index.json que o gerador escreve, valida e (só com --push) grava.
//
// Regra que este arquivo existe para cumprir: rascunho não aprovado não é público.
// Metadados vão para public.vulcan_social_drafts (só service_role e a API do admin leem);
// imagens vão para o prefixo privado social-drafts/<id>/ do R2, sem domínio público.
//
// Uso:
//   node scripts/social/drafts-queue.mjs --dry-run          # monta e valida, não grava nada
//   node scripts/social/drafts-queue.mjs --push             # grava pela API interna ou direto no Supabase
//   node scripts/social/drafts-queue.mjs --dry-run --json   # saída para inspeção
//
// Gravação, em ordem de preferência:
//   1. API interna (segredo do workflow): SOCIAL_DRAFTS_API_URL + SOCIAL_DRAFTS_TOKEN
//      POST /internal/social-drafts            {drafts:[...]}  (upsert por event_key)
//      POST /internal/social-drafts/:id/images (binário, header x-page)
//   2. Direto: SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY (PostgREST, on_conflict=event_key)
//      e imagens com `aws s3 cp` para s3://R2_BUCKET/social-drafts/<id>/page-N.png
//      (R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY), igual ao r2-sync.
import { readFileSync, existsSync } from 'node:fs'
import { join, basename } from 'node:path'
import { execFileSync } from 'node:child_process'

const args = process.argv.slice(2)
const flag = (n) => args.includes(n)
const opt = (n, d) => { const i = args.indexOf(n); return i >= 0 ? args[i + 1] : d }

const DIR = opt('--dir', 'social-drafts')
const PUSH = flag('--push')
const JSON_OUT = flag('--json')
const STATES = ['ready', 'failed', 'posted', 'discarded']
const PUBLIC_HINTS = ['r2.dev', 'pub-', 'cdn.', 'media.vulcao.org', 'https://vulcao.org/media']

const slugify = (s, n = 60) => String(s || '')
  .normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
  .toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, n) || 'post'

const WORKER = { inmet: 'avisos', barragens: 'barragens', noticia: 'noticias', institucional: 'boletim' }

function category(post) {
  if (post.kind === 'inmet') return slugify(post.title || post.kicker || 'aviso', 40)
  if (post.kind === 'barragens') return 'boletim-anm'
  if (post.kind === 'institucional') return 'boletim'
  const k = slugify(post.kicker || '', 40)
  return k || 'noticia'
}

function rows(index) {
  return (index.posts || []).map((p) => {
    const id = p.id
    const slug = p.slug || id.replace(/^\d{4}-\d{2}-\d{2}-/, '')
    const caption = (p.caption || (p.caption_file && existsSync(join(DIR, basename(p.caption_file)))
      ? readFileSync(join(DIR, basename(p.caption_file)), 'utf8') : '') || '').trim()
    // JPEG por página: é o formato que a publicação no Instagram aceita. Quando o gerador
    // ainda não gerou o JPEG, cai para o PNG (serve no caminho manual, não no automático).
    const pngs = (p.images || [p.png]).filter(Boolean)
    const jpgs = (p.jpegs || []).filter(Boolean)
    const pages = jpgs.length === pngs.length && jpgs.length ? jpgs : pngs
    const ext = pages === jpgs ? 'jpg' : 'png'
    const images = pages.map((f, i) => ({
      src: `social-drafts/${id}/page-${i + 1}.${ext}`,
      alt_pt: `${p.title || id} (página ${i + 1} de ${pages.length})`,
      page: i + 1,
      _local: join(DIR, basename(f)),
    }))
    const src = p.source || {}
    const row = {
      id,
      event_key: p.key || id,
      worker: WORKER[p.kind] || p.kind,
      category: category(p),
      title_pt: (p.title || '').trim(),
      title_en: null,
      caption_pt: caption,
      caption_en: null,
      slug,
      images: images.map(({ _local, ...rest }) => rest),
      sources: [{ name: src.name || '', url: src.url || '', collected_at: p.created_at || null }],
      state: 'ready',
      error: null,
      generated_at: p.created_at || null,
      posted_at: null,
      posted_url: null,
      posted_by: null,
      channels: [],
    }
    return { row, local: images.map((i) => i._local) }
  })
}

function validate(list) {
  const errors = []
  const seen = new Set()
  for (const { row, local } of list) {
    const tag = row.id || '(sem id)'
    for (const f of ['id', 'event_key', 'worker', 'category', 'title_pt', 'slug']) {
      if (!row[f]) errors.push(`${tag}: campo vazio ${f}`)
    }
    if (!row.caption_pt) errors.push(`${tag}: legenda vazia (state deve ser failed, não ready)`)
    else if (row.caption_pt.length < 40) errors.push(`${tag}: legenda curta demais (${row.caption_pt.length} caracteres)`)
    if (!STATES.includes(row.state)) errors.push(`${tag}: state inválido ${row.state}`)
    if (!row.images.length) errors.push(`${tag}: nenhuma imagem`)
    for (const im of row.images) {
      if (!String(im.src || '').startsWith('social-drafts/')) errors.push(`${tag}: imagem fora do prefixo privado (${im.src})`)
      for (const hint of PUBLIC_HINTS) {
        if (String(im.src || '').includes(hint)) errors.push(`${tag}: imagem aponta para caminho público (${im.src})`)
      }
    }
    local.forEach((f, i) => { if (!existsSync(f)) errors.push(`${tag}: arquivo da página ${i + 1} não existe (${f})`) })
    if (!row.sources[0]?.url || !/^https?:\/\//.test(row.sources[0].url)) errors.push(`${tag}: fonte sem url`)
    if (!row.generated_at) errors.push(`${tag}: sem generated_at`)
    if (seen.has(row.event_key)) errors.push(`${tag}: event_key repetido (${row.event_key})`)
    seen.add(row.event_key)
  }
  return errors
}

async function pushViaApi(list) {
  const base = process.env.SOCIAL_DRAFTS_API_URL
  const token = process.env.SOCIAL_DRAFTS_TOKEN
  if (!base || !token) throw new Error('SOCIAL_DRAFTS_API_URL e SOCIAL_DRAFTS_TOKEN são obrigatórios no modo API')
  const auth = { authorization: `Bearer ${token}` }
  const r = await fetch(`${base.replace(/\/$/, '')}/internal/social-drafts`, {
    method: 'POST', headers: { ...auth, 'content-type': 'application/json' },
    body: JSON.stringify({ drafts: list.map((x) => x.row) }),
  })
  if (!r.ok) throw new Error(`API recusou os metadados: HTTP ${r.status} ${await r.text()}`)
  for (const { row, local } of list) {
    for (let i = 0; i < local.length; i++) {
      const body = readFileSync(local[i])
      const up = await fetch(`${base.replace(/\/$/, '')}/internal/social-drafts/${encodeURIComponent(row.id)}/images`, {
        method: 'POST', headers: { ...auth, 'content-type': 'image/png', 'x-page': String(i + 1) }, body,
      })
      if (!up.ok) throw new Error(`API recusou a página ${i + 1} de ${row.id}: HTTP ${up.status} ${await up.text()}`)
    }
  }
  return 'api'
}

function pushDirect(list) {
  const url = process.env.SUPABASE_URL
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY
  // Bucket separado, e não um prefixo no bucket público: se o bucket do site é servido por
  // media.vulcao.org, qualquer prefixo dele é público. Rascunho não pode ser.
  const bucket = process.env.R2_DRAFTS_BUCKET
  const account = process.env.R2_ACCOUNT_ID
  if (!url || !key) throw new Error('SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY são obrigatórios no modo direto')
  if (!bucket || !account) throw new Error('R2_DRAFTS_BUCKET e R2_ACCOUNT_ID são obrigatórios para subir as imagens')
  if (bucket === process.env.R2_BUCKET && process.env.ALLOW_SHARED_BUCKET !== '1') {
    throw new Error('R2_DRAFTS_BUCKET igual ao bucket público do site: use um bucket privado (ou ALLOW_SHARED_BUCKET=1 se ele não tiver rota pública)')
  }
  const body = JSON.stringify(list.map((x) => x.row))
  const r = execFileSync('curl', ['-sS', '-X', 'POST', `${url.replace(/\/$/, '')}/rest/v1/vulcan_social_drafts`,
    '-H', `apikey: ${key}`, '-H', `authorization: Bearer ${key}`,
    '-H', 'content-type: application/json', '-H', 'prefer: resolution=merge-duplicates,return=minimal',
    '--data-binary', body], { encoding: 'utf8' })
  if (r && r.trim()) throw new Error(`Supabase respondeu: ${r.trim().slice(0, 300)}`)
  for (const { row, local } of list) {
    for (let i = 0; i < local.length; i++) {
      execFileSync('aws', ['s3', 'cp', local[i], `s3://${bucket}/social-drafts/${row.id}/page-${i + 1}.png`,
        '--endpoint-url', `https://${account}.r2.cloudflarestorage.com`, '--only-show-errors'], { encoding: 'utf8' })
    }
  }
  return 'direct'
}

const indexPath = join(DIR, 'index.json')
if (!existsSync(indexPath)) {
  console.error(`sem ${indexPath}: rode o gerador antes`)
  process.exit(2)
}
const list = rows(JSON.parse(readFileSync(indexPath, 'utf8')))
const errors = validate(list)

if (JSON_OUT) {
  console.log(JSON.stringify({ count: list.length, errors, drafts: list.map((x) => x.row) }, null, 2))
} else {
  for (const { row } of list) {
    console.log(`${row.state.padEnd(8)} ${row.worker.padEnd(10)} ${row.category.padEnd(18)} ${row.images.length}p  ${row.id}`)
  }
  console.log(`\n${list.length} rascunho(s); ${errors.length} problema(s)`)
  for (const e of errors) console.log('  ! ' + e)
}

if (errors.length) process.exit(1)

if (PUSH) {
  try {
    const mode = process.env.SOCIAL_DRAFTS_API_URL ? await pushViaApi(list) : pushDirect(list)
    console.log(`gravado via ${mode}: ${list.length} rascunho(s), imagens no prefixo privado social-drafts/`)
  } catch (e) {
    console.error('falhou, nada publicado: ' + (e.message ?? e))
    process.exit(1)
  }
} else if (!JSON_OUT) {
  console.log('modo seco: nada gravado. Use --push para gravar.')
}
