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

export async function collectAlerts() {
  const j = await fetchAvisos()
  const active = pick(j.hoje, 'em vigor')
  const upcoming = pick(j.futuro, 'previsto')
  return {
    generated_at: new Date().toISOString(),
    source: { name: 'INMET, avisos meteorologicos ativos', url: 'https://portal.inmet.gov.br/avisos', api: API },
    municipalities: cities.length,
    active, upcoming,
    note: 'Avisos do INMET filtrados pelos codigos IBGE dos municipios do observatorio. Um aviso pode cobrir centenas de municipios; aqui aparecem apenas os que incluem os nossos.',
  }
}

if (process.argv[1]?.endsWith('collect-alerts.mjs')) console.log(JSON.stringify(await collectAlerts(), null, 1))
