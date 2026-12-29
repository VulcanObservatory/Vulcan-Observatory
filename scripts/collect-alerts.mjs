// INMET severe-weather warnings (avisos meteorologicos) that cover the observatory's municipalities.
// The API returns every active warning in the country, each with the IBGE codes it covers, so the filter is
// exact: a warning is ours only when one of our municipality codes is in its list. Nothing is inferred.
import { readFileSync } from 'node:fs'
import { UA } from './lib.mjs'

const API = 'https://apiprevmet3.inmet.gov.br/avisos/ativos'
const cities = JSON.parse(readFileSync(new URL('./municipios-config.json', import.meta.url), 'utf8')).cities
const byCode = new Map(cities.map((c) => [String(c.ibge), c.name]))

const stamp = (date, hour) => (date ? `${String(date).slice(0, 10)}${hour ? ` ${hour}` : ''}` : null)

function pick(list, when) {
  const out = []
  for (const a of list ?? []) {
    const codes = new Set(String(a.geocodes ?? '').split(','))
    const ours = [...codes].filter((c) => byCode.has(c)).map((c) => byCode.get(c))
    if (!ours.length) continue
    out.push({
      id: a.id, when, severity: a.severidade, condition: a.descricao ?? null,
      risks: a.riscos ?? [], description: a.descricao ?? null, instructions: a.instrucoes ?? null,
      start: stamp(a.data_inicio, a.hora_inicio), end: stamp(a.data_fim, a.hora_fim),
      cities: ours.sort((x, y) => x.localeCompare(y, 'pt')), states: a.estados ?? null,
      // tamanho real do aviso: quantos municipios ele cobre e em quantos estados. Sem isso o post
      // dizia "13 cidades", que e so o nosso recorte, nao a area do aviso.
      municipalities_total: codes.size,
      states_count: String(a.estados ?? '').split(',').filter((x) => x.trim()).length,
      url: `https://avisos.inmet.gov.br/${a.id}`,
    })
  }
  return out.sort((x, y) => (x.start ?? '').localeCompare(y.start ?? '') || String(x.severity).localeCompare(String(y.severity)))
}

// The runner failed once with a bare "fetch failed" while the API answered fine from a browser and from here,
// so try again with backoff and, as a last resort, over plain http. The payload is public JSON either way.
async function fetchAvisos() {
  const tries = [API, API, API.replace('https://', 'http://')]
  let last = 'sem resposta'
  for (let i = 0; i < tries.length; i++) {
    try {
      const r = await fetch(tries[i], { headers: { 'user-agent': UA, accept: 'application/json', connection: 'close' }, signal: AbortSignal.timeout(45000) })
      if (!r.ok) { last = `HTTP ${r.status}`; continue }
      return await r.json()
    } catch (e) { last = String(e.message ?? e) }
    if (i < tries.length - 1) await new Promise((ok) => setTimeout(ok, 2000 * (i + 1)))
  }
  throw new Error(`INMET: ${last}`)
}

// CEMADEN (Centro Nacional de Monitoramento e Alertas de Desastres Naturais): the alerts panel reads its table from
// this JSON endpoint, with the IBGE code of each municipality, so the filter is exact like the INMET one.
const CEMADEN = 'https://painelalertas.cemaden.gov.br/wsAlertas2'
const CEM_LEVEL = { 'Muito Alto': 3, 'Alto': 2, 'Moderado': 1 }

export async function collectCemaden() {
  let j = null, last = 'sem resposta'
  for (let i = 0; i < 3 && !j; i++) {
    try {
      const r = await fetch(CEMADEN, { headers: { 'user-agent': UA, accept: 'application/json' }, signal: AbortSignal.timeout(45000) })
      if (!r.ok) { last = `HTTP ${r.status}`; continue }
      j = await r.json()
    } catch (e) { last = String(e.message ?? e) }
    if (!j && i < 2) await new Promise((ok) => setTimeout(ok, 2000 * (i + 1)))
  }
  if (!j) throw new Error(`CEMADEN: ${last}`)
  const alerts = (j.alertas ?? [])
    .filter((a) => byCode.has(String(a.codibge)))
    .map((a) => ({
      id: a.cod_alerta, city: byCode.get(String(a.codibge)), uf: a.uf, event: a.evento, level: a.nivel,
      level_rank: CEM_LEVEL[a.nivel] ?? 1, created: (a.datahoracriacao ?? '').slice(0, 16), updated: (a.ult_atualizacao ?? '').slice(0, 16),
      lat: a.latitude, lon: a.longitude,
    }))
  return {
    updated: j.atualizado ?? null,
    source: { name: 'CEMADEN, painel de alertas', url: 'https://painelalertas.cemaden.gov.br/', api: CEMADEN },
    alerts,
    note: 'Alertas do CEMADEN filtrados pelo codigo IBGE dos municipios do observatorio. Lista vazia significa que nenhum dos nossos municipios tem alerta agora.',
  }
}

export async function collectAlerts() {
  const j = await fetchAvisos()
  const active = pick(j.hoje, 'em vigor')
  const upcoming = pick(j.futuro, 'previsto')
  // CEMADEN failing must not lose the INMET warnings: the block simply comes out empty with a note.
  const cem = await collectCemaden().catch((e) => ({ updated: null, source: { name: 'CEMADEN, painel de alertas', url: 'https://painelalertas.cemaden.gov.br/', api: CEMADEN }, alerts: [], error: String(e.message ?? e) }))
  return {
    generated_at: new Date().toISOString(),
    source: { name: 'INMET, avisos meteorologicos ativos', url: 'https://avisos.inmet.gov.br', api: API },
    municipalities: cities.length,
    active, upcoming,
    cemaden: cem,
    note: 'Avisos do INMET filtrados pelos codigos IBGE dos municipios do observatorio. Um aviso pode cobrir centenas de municipios; aqui aparecem apenas os que incluem os nossos.',
  }
}

if (process.argv[1]?.endsWith('collect-alerts.mjs')) console.log(JSON.stringify(await collectAlerts(), null, 1))
