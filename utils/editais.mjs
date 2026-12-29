export const STATES = ['aberto', 'previsto', 'continuo', 'conferir', 'encerrado']
export const SCOPES = ['territorio', 'entorno', 'mg-sp', 'brasil', 'internacional']
export const MAX_CONFIRMATION_AGE_DAYS = 14
const dayMs = 86_400_000
const datePattern = /^(\d{4}-\d\d-\d\d)(?:T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,3})?(?:Z|[+-](?:0\d|1[0-4]):[0-5]\d))?$/
const dayFormatter = new Intl.DateTimeFormat('sv-SE', { timeZone: 'America/Sao_Paulo', year: 'numeric', month: '2-digit', day: '2-digit' })
export const fold = (value = '') => String(value).normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim()
const text = (value, max) => typeof value === 'string' && value.trim().length <= max ? value.trim() : ''
export const localDay = (now = new Date()) => dayFormatter.format(now)

export function validDate(value) {
  if (typeof value !== 'string') return false
  const match = datePattern.exec(value)
  if (!match || !Number.isFinite(Date.parse(value))) return false
  const d = new Date(match[1] + 'T00:00:00Z')
  return Number.isFinite(d.valueOf()) && d.toISOString().slice(0, 10) === match[1]
}

function safeUrl(value) {
  if (typeof value !== 'string' || value.length > 1800) return ''
  try {
    const u = new URL(value)
    return u.protocol === 'https:' && !u.username && !u.password && u.hostname.includes('.') ? u.href : ''
  } catch { return '' }
}

const number = value => typeof value === 'number' && Number.isFinite(value) && value > 0 && value <= 1e12 ? value : null
function projectAmount(v) {
  if (!v || !['BRL', 'USD', 'GBP', 'EUR'].includes(v.moeda)) return null
  const out = { moeda: v.moeda, unidade: text(v.unidade, 120), condicao: text(v.condicao, 450), minimo: number(v.minimo), maximo: number(v.maximo), total: number(v.total), fixo: number(v.fixo), faixas: Array.isArray(v.faixas) ? v.faixas.slice(0, 8).map(number).filter(Boolean) : [] }
  if (out.minimo && out.maximo && out.minimo > out.maximo) return null
  return out.condicao || (out.unidade && (out.minimo || out.maximo || out.total || out.fixo || out.faixas.length)) ? out : null
}

function getProgram(row) {
  const words = fold(`${row.titulo} ${row.modalidade}`)
  if (/\bpnab\b|politica nacional aldir blanc/.test(words) && !/\bnao pnab\b/.test(words)) return 'PNAB'
  if (/\b(icms|leic|incentivo fiscal)\b/.test(words)) return 'Incentivo fiscal'
  if (/\bproac\b/.test(words)) return 'ProAC'
  if (/\b(osc|mrosc)\b/.test(words) && /termo de colaboracao/.test(words)) return 'MROSC'
  if (/\bmatchfunding\b|financiamento coletivo/.test(words)) return 'Financiamento coletivo'
  return 'Outros fomentos'
}

function getScope(row, territory) {
  if (row.municipio) return territory.has(fold(row.municipio)) ? 'territorio' : 'entorno'
  if (['MG', 'SP'].includes(row.estado)) return 'mg-sp'
  if (/^brasil\b/.test(fold(row.abrangencia))) return 'brasil'
  if (/\b(internacional|america latina|paises elegiveis)\b/.test(fold(row.abrangencia))) return 'internacional'
  return ''
}

// Only accept the approved public projection, never a raw scraper response.
export function projectEditais(input, territoryNames, now = new Date()) {
  const today = localDay(now)
  const territory = new Set(territoryNames.map(fold))
  const unique = new Map()
  for (const raw of Array.isArray(input) ? input.slice(0, 1000) : []) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue
    const { abertura, prazo, verificado_em } = raw
    if (!validDate(verificado_em) || verificado_em.length !== 10 || verificado_em > today) continue
    if ((abertura != null && !validDate(abertura)) || (prazo != null && !validDate(prazo))) continue
    if (abertura && prazo && dateOrder(abertura, false) > dateOrder(prazo, true)) continue
    const row = {
      titulo: text(raw.titulo, 220), orgao: text(raw.orgao, 240), url_oficial: safeUrl(raw.url_oficial),
      abertura: abertura ?? null, prazo: prazo ?? null, verificado_em,
      estado: ['MG', 'SP'].includes(raw.estado) ? raw.estado : '', municipio: text(raw.municipio, 90),
      abrangencia: text(raw.abrangencia, 240), modalidade: text(raw.modalidade, 360), valor: projectAmount(raw.valor),
    }
    if (!row.titulo || !row.orgao || !row.url_oficial || !row.modalidade) continue
    const scope = getScope(row, territory)
    if (!scope) continue
    const u = new URL(row.url_oficial)
    u.hash = ''
    for (const k of [...u.searchParams.keys()]) if (/^(utm_|fbclid$|gclid$)/i.test(k)) u.searchParams.delete(k)
    u.searchParams.sort()
    const id = `${u.href.replace(/\/$/, '')}|${fold(row.titulo)}`
    const previous = unique.get(id)
    if (!previous || previous.verificado_em < row.verificado_em) unique.set(id, { ...row, id, scope, program: getProgram(row) })
  }
  return [...unique.values()]
}

function dateOrder(date, isEnd) {
  return Date.parse(date.length === 10 ? `${date}T${isEnd ? '23:59:59.999' : '00:00:00'}-03:00` : date)
}

export function editalStatus(row, now = new Date()) {
  const today = localDay(now)
  if (row.prazo && now.getTime() > dateOrder(row.prazo, true)) return 'encerrado'
  if (/\b(encerrado|encerrada|cancelado|cancelada|suspenso|suspensa)\b/.test(fold(row.modalidade))) return 'conferir'
  const age = (Date.parse(today) - Date.parse(row.verificado_em)) / dayMs
  if (!Number.isFinite(age) || age < 0 || age > MAX_CONFIRMATION_AGE_DAYS) return 'conferir'
  if (row.abertura && now.getTime() < dateOrder(row.abertura, false)) return 'previsto'
  if (row.prazo && row.abertura) return 'aberto'
  if (!row.prazo && /\bfluxo continuo\b/.test(fold(row.modalidade))) return 'continuo'
  return 'conferir'
}

export function formatEditalDate(date) {
  if (!validDate(date)) return ''
  if (date.length === 10) return date.split('-').reverse().join('/')
  return new Intl.DateTimeFormat('pt-BR', { dateStyle: 'short', timeStyle: 'short', timeZone: 'America/Sao_Paulo' }).format(new Date(date)) + ' (Brasília)'
}

export function sortEditais(a, b) {
  return STATES.indexOf(a.status) - STATES.indexOf(b.status)
    || (a.prazo ? dateOrder(a.prazo, true) : Infinity) - (b.prazo ? dateOrder(b.prazo, true) : Infinity)
    || a.titulo.localeCompare(b.titulo, 'pt-BR')
}
