// Barragens da região, cruzando cadastros:
//  - SIGBM/ANM (dados abertos, CSV diário): barragens de mineração do país, com ficha técnica
//  - FEAM/SEMAD-MG e SNISB/ANA: barragens de resíduo industrial, abastecimento e energia que o SIGBM não tem
//    (curadoria datada em scripts/sources/dams-extra.json, com a fonte em cada registro)
//  - MPMG "Desativando Bombas-relógio": volume e andamento da descaracterização das ARB da Alcoa
//  - DME Poços de Caldas: níveis semanais de Bortolan e Cipó (PDF oficial, atualizado às segundas)
// Grava public/data/dam-registry.json.
//
// Forma do JSON (campos que a página /barragens consome):
//   counts           { registered, by_level, alert_or_emergency }
//   region.dams[]    barragens dos 7 municípios: name, municipality, uf, level, cri, dpa,
//                    volume_m3, owner, type, lat, lon, geo_source, geo_precision, km
//   radius.dams[]    barragens num raio de 150 km do centro de Poços de Caldas (mesmos campos)
//   country_alert    { total, with_coordinates, by_level, dams[] } — TODA barragem do país em
//                    nível de alerta ou emergência (hoje 75), uma linha por barragem, com
//                    lat/lon: é essa lista que vira o mapa "Brasil · N em alerta"
//   country_urgent[] as 4 mais graves do país, com link do MPMG
//   reservoirs       níveis semanais de Bortolan e Cipó (DME)
// lat/lon vêm do SIGBM (graus/minutos/segundos convertidos para decimal) ou, nas barragens
// curadas, do OSM (geo_precision diz se é a barragem, o reservatório ou a planta inteira).
import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { UA } from './lib.mjs'

const CSV = 'https://dadosabertos.anm.gov.br/SIGBM/Barragens.csv'
const DME_PDF = 'https://www.dmepc.com.br/images/arquivos/reservatorios/Monitoramento_Reservatorios_2026.pdf'
const REGION = [['MG', 'CALDAS'], ['MG', 'POCOS DE CALDAS'], ['MG', 'ANDRADAS'], ['MG', 'SANTA RITA DE CALDAS'], ['MG', 'IBITIURA DE MINAS'], ['SP', 'AGUAS DA PRATA'], ['SP', 'SAO JOAO DA BOA VISTA']]
const CENTER = { name: 'Poços de Caldas', lat: -21.7878, lon: -46.5614 }
const RADIUS_KM = 150

// Barragens com página no MPMG (foto oficial + documentos): usado no bloco das mais urgentes do país.
const MPMG = {
  'BARRAGEM SERRA AZUL': 'barragem-serra-azul',
  'SERRA AZUL': 'barragem-serra-azul',
  'SUL SUPERIOR': 'barragem-sul-superior',
  'FORQUILHA II': 'barragem-forquilha-ii',
  'FORQUILHA III': 'barragem-forquilha-iii',
  'B5': 'barragem-b5',
  'BACIA DO CASTANHEIRA': null,
  'DIQUE DO GROTÃO': null,
}

const norm = (s) => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toUpperCase().replace(/\s+/g, ' ').trim()

// RFC4180 CSV (o arquivo da ANM tem campos entre aspas com vírgula e quebra de linha).
function parseCsv(text) {
  const rows = []
  let row = [], cell = '', q = false
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (q) {
      if (c === '"') {
        if (text[i + 1] === '"') { cell += '"'; i++ } else q = false
      } else cell += c
    } else if (c === '"') q = true
    else if (c === ',') { row.push(cell); cell = '' }
    else if (c === '\n') { row.push(cell); cell = ''; if (row.length > 1) rows.push(row); row = [] }
    else if (c !== '\r') cell += c
  }
  if (cell || row.length) { row.push(cell); if (row.length > 1) rows.push(row) }
  return rows
}

function decode(buf) {
  try { return new TextDecoder('utf-8', { fatal: true }).decode(buf) } catch {}
  return new TextDecoder('windows-1252').decode(buf)
}

const LEVEL_ORDER = { 'Emergência Nivel 3': 4, 'Emergência Nivel 2': 3, 'Emergência Nivel 1': 2, 'Nível de Alerta': 1, 'Sem emergência': 0 }
const CLASS_ORDER = { Alta: 3, Média: 2, Baixa: 1 }

function coord(s) {
  const m = String(s || '').match(/(-?\d+)[^\d]+(\d+)'([\d.]+)/)
  if (!m) return null
  const v = Math.abs(+m[1]) + +m[2] / 60 + +m[3] / 3600
  return String(s).trim().startsWith('-') ? -v : v
}

function distanceKm(lat, lon) {
  if (lat == null || lon == null) return null
  const p1 = (CENTER.lat * Math.PI) / 180, p2 = (lat * Math.PI) / 180
  const dp = p2 - p1, dl = ((lon - CENTER.lon) * Math.PI) / 180
  const h = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2
  return Math.round(2 * 6371 * Math.asin(Math.sqrt(h)))
}

const num = (s) => {
  const v = String(s || '').replace(/\./g, '').replace(',', '.').trim()
  const n = Number(v)
  return Number.isFinite(n) && v !== '' ? n : null
}
const dash = (s) => {
  const v = String(s || '').trim()
  return v && v !== '-' && v !== '0.00' ? v : null
}

function sigbmDam(r, col) {
  const lat = coord(r[col.Latitude]), lon = coord(r[col.Longitude])
  return {
    id: 'sigbm-' + r[col.ID],
    name: r[col.Nome].trim(),
    owner: r[col.Empreendedor].trim(),
    municipality: r[col['Município']].trim(),
    uf: r[col.UF].trim(),
    level: r[col['Nível de Emergência']].trim() || 'Sem emergência',
    cri: dash(r[col['Categoria de Risco - CRI']]),
    dpa: dash(r[col['Dano Potencial Associado - DPA']]),
    status: dash(r[col['Situação Operacional']]),
    structure: dash(r[col['Estrutura com o Objetivo de Contenção']]),
    type: 'mineração',
    ore: dash(r[col['Minério principal presente no reservatório']]),
    volume_m3: num(r[col['Volume atual do Reservatório (m³)']]),
    height_m: num(r[col['Altura máxima atual (m)']]),
    height_project_m: num(r[col['Altura máxima do projeto licenciado (m)']]),
    crest_m: num(r[col['Comprimento atual da crista (m)']]),
    pnsb: r[col['Inserido na PNSB']].trim() === 'Sim',
    paebm: r[col['Necessita de PAEBM']].trim() === 'Sim',
    dce_at: dash(r[col['Data da Finalização da DCE']]),
    people_downstream: dash(r[col['Número de pessoas possivelmente afetadas a jusante em caso de rompimento da barragem']]),
    environmental: dash(r[col['Impacto ambiental']]),
    socioeconomic: dash(r[col['Impacto sócio-econômico']]),
    construction: dash(r[col['Método construtivo da barragem']]),
    foundation: dash(r[col['Tipo de fundação']]),
    registry: 'SIGBM/ANM',
    source: 'SIGBM/ANM, dados abertos',
    lat, lon,
    geo_source: lat != null && lon != null ? 'SIGBM/ANM (CSV)' : null,
    geo_precision: lat != null && lon != null ? 'barragem' : null,
    km: distanceKm(lat, lon),
  }
}

function extraDam(d) {
  return {
    id: 'extra-' + norm(d.short || d.name).toLowerCase().replace(/[^a-z0-9]+/g, '-'),
    name: d.name,
    short: d.short || d.name,
    owner: d.owner,
    municipality: d.municipality,
    uf: d.uf,
    level: d.level || null,
    cri: d.cri || null,
    dpa: d.dpa || null,
    status: d.status || null,
    structure: d.structure || null,
    type: d.type || null,
    volume_m3: d.volume_m3 ?? null,
    height_m: d.height_m ?? null,
    mount_up: d.mount_up ?? null,
    stability: d.stability ?? null,
    pae: d.pae ?? null,
    mpmg_slug: d.mpmg_slug || null,
    mpmg_url: d.mpmg_url || null,
    mpmg_forecast: d.mpmg_forecast || null,
    mpmg_progress: d.mpmg_progress ?? null,
    registry: d.registry || 'FEAM/SNISB',
    source: d.source || 'FEAM/SEMAD-MG',
    as_of: d.as_of || null,
    lat: d.lat ?? null,
    lon: d.lon ?? null,
    geo_source: d.geo_source || null,
    geo_precision: d.geo_precision || null,
    km: distanceKm(d.lat ?? null, d.lon ?? null),
  }
}

async function fetchText(url, timeout = 60000) {
  const res = await fetch(url, { headers: { 'user-agent': UA, accept: '*/*' }, signal: AbortSignal.timeout(timeout) })
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`)
  return { text: await res.text(), res }
}

// MPMG: volume, previsão e andamento da descaracterização de cada ARB com página própria.
async function mpmgEnrich(dams) {
  const out = []
  for (const d of dams) {
    if (!d.mpmg_slug) { out.push(d); continue }
    try {
      const { text } = await fetchText(`https://barragens.mpmg.mp.br/${d.mpmg_slug}`)
      const vol = text.match(/Volume:\s*([^<]{1,40})/i)
      const prev = text.match(/Previs[^:]{0,4}:\s*([0-9]{2}\/[0-9]{4})/i)
      const pct = text.match(/Andamento[\s\S]{0,200}?(\d{1,3})\s*%/i)
      const foto = text.match(/<img[^>]+src="([^"]*uploads\/[^"]*\.(?:webp|jpg|png))"/i)
      out.push({
        ...d,
        mpmg_url: `https://barragens.mpmg.mp.br/${d.mpmg_slug}`,
        mpmg_volume: vol ? vol[1].trim() : null,
        mpmg_forecast: prev ? prev[1] : null,
        mpmg_progress: pct ? +pct[1] : null,
        mpmg_photo: foto ? foto[1] : null,
      })
    } catch { out.push(d) }
  }
  return out
}

// DME: níveis semanais de Bortolan e Cipó, direto do PDF oficial (atualizado toda segunda).
async function dmeLevels() {
  try {
    const res = await fetch(DME_PDF, { headers: { 'user-agent': UA }, signal: AbortSignal.timeout(90000) })
    if (!res.ok) throw new Error('HTTP ' + res.status)
    const buf = Buffer.from(await res.arrayBuffer())
    if (buf.subarray(0, 5).toString() !== '%PDF-') throw new Error('não é PDF')
    const tmp = '/tmp/dme-reservatorios.pdf'
    writeFileSync(tmp, buf)
    const txt = execFileSync('pdftotext', ['-layout', tmp, '-'], { encoding: 'utf8', maxBuffer: 1 << 26 })
    // O PDF põe a data na coluna da esquerda, entre as linhas de Bortolan e Cipó da mesma semana.
    const items = []
    for (const line of txt.split('\n')) {
      const dm = line.match(/(\d{2})\/(\d{2})\/(\d{4})/)
      const nm = line.match(/(Bortolan|Cip[óo])/i)
      if (nm && /\d+\s*%|\d+\s*cm/i.test(line)) {
        const pct = line.match(/([\d.,]+)\s*%/)
        const lvl = line.match(/(-?\d+)\s*cm\s*(positivos?|negativos?)/i)
        items.push({ kind: 'row', name: nm[1], level: lvl ? `${lvl[1]} cm ${lvl[2].toLowerCase()}` : null, volume_pct: pct ? Number(pct[1].replace(',', '.')) : null })
      } else if (dm) {
        items.push({ kind: 'date', date: `${dm[1]}/${dm[2]}/${dm[3]}` })
      }
    }
    const rows = []
    let lastDate = null
    for (let i = 0; i < items.length; i++) {
      if (items[i].kind === 'date') { lastDate = items[i].date; continue }
      const next = items[i + 1], prev = items[i - 1]
      const date = next && next.kind === 'date' ? next.date : prev && prev.kind === 'date' ? prev.date : lastDate
      rows.push({ ...items[i], date })
    }
    // a última medição de cada reservatório
    const last = {}
    for (const r of rows) if (r.date) last[r.name.toLowerCase().replace('ó', 'o')] = r
    return { as_of: Object.values(last).map((r) => r.date).sort().pop() || null, reservoirs: Object.values(last) }
  } catch (e) {
    return { as_of: null, reservoirs: [], error: String(e.message || e) }
  }
}

// As mais urgentes do país: emergência 3 e 2 primeiro; depois emergência 1 por DPA e volume.
function countryUrgent(all, limit = 4) {
  const rank = (d) => [LEVEL_ORDER[d.level] ?? 0, CLASS_ORDER[d.dpa] ?? 0, CLASS_ORDER[d.cri] ?? 0, d.volume_m3 ?? 0]
  const sorted = [...all].filter((d) => (LEVEL_ORDER[d.level] ?? 0) >= 2).sort((a, b) => {
    const ra = rank(a), rb = rank(b)
    for (let i = 0; i < ra.length; i++) if (ra[i] !== rb[i]) return rb[i] - ra[i]
    return a.name.localeCompare(b.name, 'pt-BR')
  })
  return sorted.slice(0, limit).map((d) => ({
    name: d.name, municipality: d.municipality, uf: d.uf, level: d.level, dpa: d.dpa, cri: d.cri,
    volume_m3: d.volume_m3, owner: d.owner, lat: d.lat, lon: d.lon,
    mpmg_slug: MPMG[norm(d.name)] || null,
    mpmg_url: MPMG[norm(d.name)] ? `https://barragens.mpmg.mp.br/${MPMG[norm(d.name)]}` : null,
  }))
}

// Camada do país: toda barragem em nível de alerta ou emergência, uma linha por barragem,
// com coordenada para o mapa (SIGBM traz Latitude/Longitude em graus/minutos/segundos).
function countryAlert(all) {
  const rows = all
    .filter((d) => (LEVEL_ORDER[d.level] ?? 0) > 0)
    .sort((a, b) => {
      const lv = (x) => LEVEL_ORDER[x.level] ?? 0
      if (lv(a) !== lv(b)) return lv(b) - lv(a)
      if ((CLASS_ORDER[a.dpa] ?? 0) !== (CLASS_ORDER[b.dpa] ?? 0)) return (CLASS_ORDER[b.dpa] ?? 0) - (CLASS_ORDER[a.dpa] ?? 0)
      return (CLASS_ORDER[b.cri] ?? 0) - (CLASS_ORDER[a.cri] ?? 0)
    })
  return rows.map((d) => ({
    id: d.id,
    name: d.name,
    municipality: d.municipality,
    uf: d.uf,
    level: d.level,
    cri: d.cri,
    dpa: d.dpa,
    owner: d.owner,
    type: d.type,
    volume_m3: d.volume_m3,
    lat: d.lat,
    lon: d.lon,
    geo_source: d.geo_source,
    km: d.km,
  }))
}

function regionSort(a, b) {
  const lv = (x) => (x.level ? (LEVEL_ORDER[x.level] ?? 0) : 0)
  if (lv(a) !== lv(b)) return lv(b) - lv(a)
  const dp = (x) => CLASS_ORDER[x.dpa] ?? 0
  if (dp(a) !== dp(b)) return dp(b) - dp(a)
  const t = (x) => ({ mineração: 3, 'resíduo industrial': 2, abastecimento: 1, energia: 0 }[x.type] ?? 0)
  if (t(a) !== t(b)) return t(b) - t(a)
  return (b.volume_m3 ?? 0) - (a.volume_m3 ?? 0)
}

export async function collectDamRegistry() {
  // The GitHub runner failed once with a bare "fetch failed" while the CSV answered fine from a browser and
  // from here, so try again with backoff and, as a last resort, over plain http. The file is public either way.
  const tries = [CSV, CSV, CSV.replace('https://', 'http://')]
  let res = null, last = 'sem resposta'
  for (let i = 0; i < tries.length; i++) {
    try {
      const r = await fetch(tries[i], { headers: { 'user-agent': UA, accept: 'text/csv,*/*', connection: 'close' }, signal: AbortSignal.timeout(120000) })
      if (!r.ok) { last = `HTTP ${r.status}`; continue }
      res = r
      break
    } catch (e) { last = String(e.message ?? e) }
    if (i < tries.length - 1) await new Promise((ok) => setTimeout(ok, 3000 * (i + 1)))
  }
  if (!res) throw new Error(`SIGBM CSV: ${last}`)
  const text = decode(Buffer.from(await res.arrayBuffer()))
  const rows = parseCsv(text)
  const head = rows.shift()
  const col = Object.fromEntries(head.map((h, i) => [h.trim(), i]))
  const missing = ['ID', 'Nome', 'Empreendedor', 'UF', 'Município', 'Nível de Emergência'].filter((k) => !(k in col))
  if (missing.length) throw new Error(`SIGBM CSV sem colunas: ${missing.join(', ')}`)

  const all = rows.map((r) => sigbmDam(r, col))
  const byLevel = {}
  for (const d of all) byLevel[d.level] = (byLevel[d.level] || 0) + 1

  // cadastros complementares (FEAM/SNISB) + MPMG + DME
  const extraFile = JSON.parse(readFileSync(new URL('./sources/dams-extra.json', import.meta.url), 'utf8'))
  const extra = await mpmgEnrich(extraFile.dams.map(extraDam))
  const dme = await dmeLevels()

  const sigbmRegion = all.filter((d) => REGION.some(([uf, city]) => uf === d.uf && city === norm(d.municipality)))
  const seen = new Set(sigbmRegion.map((d) => norm(d.name)))
  const region = [...sigbmRegion, ...extra.filter((d) => !seen.has(norm(d.name)))].sort(regionSort)

  const radius = all.filter((d) => d.km != null && d.km <= RADIUS_KM).sort((a, b) => {
    const lv = (x) => LEVEL_ORDER[x.level] ?? 0
    if (lv(a) !== lv(b)) return lv(b) - lv(a)
    if ((CLASS_ORDER[a.cri] ?? 0) !== (CLASS_ORDER[b.cri] ?? 0)) return (CLASS_ORDER[b.cri] ?? 0) - (CLASS_ORDER[a.cri] ?? 0)
    if ((CLASS_ORDER[a.dpa] ?? 0) !== (CLASS_ORDER[b.dpa] ?? 0)) return (CLASS_ORDER[b.dpa] ?? 0) - (CLASS_ORDER[a.dpa] ?? 0)
    return (b.volume_m3 ?? 0) - (a.volume_m3 ?? 0)
  })
  const country = countryAlert(all)
  const withCoord = (list) => list.filter((d) => d.lat != null && d.lon != null).length
  const radiusLevels = {}
  for (const d of radius) radiusLevels[d.level] = (radiusLevels[d.level] || 0) + 1

  return {
    generated_at: new Date().toISOString(),
    source: {
      name: 'ANM, SIGBM — barragens de mineração (dados abertos)',
      url: CSV,
      updated_at: res.headers.get('last-modified') ? new Date(res.headers.get('last-modified')).toISOString().slice(0, 10) : null,
    },
    sources: [
      { layer: 'mineração', name: 'ANM/SIGBM, dados abertos (CSV diário)', url: CSV, format: 'CSV', live: true },
      { layer: 'indústria/abastecimento', name: 'FEAM/SEMAD-MG e SNISB/ANA (curadoria datada)', url: 'https://controlepopular.com.br/ambiental/barragens/municipio/3151800', format: 'JSON curado', live: false, as_of: extraFile.as_of },
      { layer: 'descaracterização', name: 'MPMG, Desativando Bombas-relógio', url: 'https://barragens.mpmg.mp.br', format: 'HTML', live: true },
      { layer: 'reservatórios', name: 'DME Poços de Caldas, monitoramento semanal', url: DME_PDF, format: 'PDF', live: true, as_of: dme.as_of },
    ],
    counts: { registered: all.length, by_level: byLevel, alert_or_emergency: all.filter((d) => (LEVEL_ORDER[d.level] ?? 0) > 0).length },
    region: {
      cities: REGION.map(([uf, city]) => `${city}/${uf}`),
      total: region.length,
      with_coordinates: withCoord(region),
      dams: region,
    },
    radius: { center: CENTER, km: RADIUS_KM, total: radius.length, by_level: radiusLevels, with_coordinates: withCoord(radius), dams: radius },
    country_alert: {
      total: country.length,
      with_coordinates: withCoord(country),
      by_level: country.reduce((acc, d) => ((acc[d.level] = (acc[d.level] || 0) + 1), acc), {}),
      dams: country,
    },
    country_urgent: countryUrgent(all, 4),
    reservoirs: dme,
  }
}

if (process.argv[1]?.endsWith('collect-dam-registry.mjs')) {
  const out = await collectDamRegistry()
  writeFileSync(process.argv[2] || 'public/data/dam-registry.json', JSON.stringify(out))
  console.log(`${out.region.dams.length} na região · ${out.radius.total} em ${out.radius.km} km · ${out.counts.registered} no país · DME ${out.reservoirs.as_of || 'sem dados'}`)
}
