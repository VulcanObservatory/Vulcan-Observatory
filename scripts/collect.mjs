// Daily collector: runs every source, never fails the whole run because one source failed, writes static JSON.
import { writeFileSync, mkdirSync, readFileSync, existsSync } from 'node:fs'
import { collectOsm } from './collect-osm.mjs'
import { collectNews } from './collect-news.mjs'
import { collectEg } from './collect-eg.mjs'
import { collectDam } from './collect-dam.mjs'
import { collectDamRegistry } from './collect-dam-registry.mjs'
import { collectAlerts } from './collect-alerts.mjs'

mkdirSync('public/data', { recursive: true })
const prev = existsSync('public/data/entities.json') ? JSON.parse(readFileSync('public/data/entities.json', 'utf8')).entities : []
const health = []
let osm = [], rss = []
try { osm = await collectOsm(); health.push({ id: 'osm', name: 'OpenStreetMap (Overpass)', url: 'https://www.openstreetmap.org', kind: 'mapa aberto', status: 'ok', items: osm.length }) }
catch (e) { osm = prev.filter((x) => x.id.startsWith('osm-')); health.push({ id: 'osm', name: 'OpenStreetMap (Overpass)', url: 'https://www.openstreetmap.org', kind: 'mapa aberto', status: 'falhou, mantendo dados anteriores', items: osm.length, note: String(e.message ?? e) }) }
const r = await collectNews(); rss = r.items; health.push(...r.health); writeFileSync('public/data/news-audit.json', JSON.stringify(r.audit))
// EG-Maps datasets: on failure the previous files stay as they are.
try {
  const eg = await collectEg()
  writeFileSync('public/data/eg-agents.json', JSON.stringify(eg.agents))
  writeFileSync('public/data/eg-claims.geojson', JSON.stringify(eg.claims))
  writeFileSync('public/data/eg-protected.geojson', JSON.stringify(eg.protectedAreas))
  writeFileSync('public/data/eg-summary.json', JSON.stringify(eg.summary))
  health.push({ id: 'eg-maps', name: 'EG-Maps (Mapa Cultura, Floresta Ativista, ANM)', url: 'https://guardioesdaterra.github.io/EG-Maps/vulcan-observatory/', kind: 'dados da organização', status: 'ok', items: eg.agents.length + eg.claims.features.length })
} catch (e) { health.push({ id: 'eg-maps', name: 'EG-Maps (Mapa Cultura, Floresta Ativista, ANM)', url: 'https://guardioesdaterra.github.io/EG-Maps/vulcan-observatory/', kind: 'dados da organização', status: 'falhou, mantendo dados anteriores', items: 0, note: String(e.message ?? e) }) }
// ANM SIGBM open data: the full registry of mining dams (region + 150 km radius).
try { const r = await collectDamRegistry(); writeFileSync('public/data/dam-registry.json', JSON.stringify(r)); health.push({ id: 'anm-sigbm', name: r.source.name, url: r.source.url, kind: 'dado oficial', status: 'ok', items: r.region.dams.length }) }
catch (e) { console.error('anm-sigbm:', e.message); health.push({ id: 'anm-sigbm', name: 'ANM, SIGBM barragens', url: 'https://dadosabertos.anm.gov.br/SIGBM/', kind: 'dado oficial', status: 'falhou, mantendo dados anteriores', items: 0, note: String(e.message ?? e) }) }
// ANM dam bulletin: on failure the previous file stays.
try { const d = await collectDam(); writeFileSync('public/data/dam-board.json', JSON.stringify(d)); health.push({ id: 'anm-barragens', name: 'ANM, boletim mensal de barragens', url: d.source.url, kind: 'dado oficial', status: 'ok', items: d.region_dams.length }) }
catch (e) { console.error('anm-barragens:', e.message); health.push({ id: 'anm-barragens', name: 'ANM, boletim mensal de barragens', url: 'https://www.gov.br/anm/pt-br/assuntos/barragens/boletim-de-barragens-de-mineracao', kind: 'dado oficial', status: 'falhou, mantendo dados anteriores', items: 0, note: String(e.message ?? e) }) }
// INMET severe-weather warnings covering our municipalities: on failure the previous file stays.
try {
  const al = await collectAlerts()
  writeFileSync('public/data/alerts.json', JSON.stringify(al))
  // CEMADEN travels in the same file; when it fails the INMET warnings are still published and the note says why.
  const cemErr = al.cemaden?.error
  health.push({ id: 'inmet-avisos', name: 'INMET e CEMADEN, avisos e alertas', url: 'https://portal.inmet.gov.br/avisos', kind: 'dado oficial', status: 'ok', items: al.active.length + al.upcoming.length + (al.cemaden?.alerts?.length ?? 0), ...(cemErr ? { note: `CEMADEN: ${cemErr}` } : {}) })
}
catch (e) { console.error('inmet-avisos:', e.message); health.push({ id: 'inmet-avisos', name: 'INMET, avisos meteorologicos', url: 'https://portal.inmet.gov.br/avisos', kind: 'dado oficial', status: 'falhou, mantendo dados anteriores', items: 0, note: String(e.message ?? e) }) }
// Keep older headlines of a feed that failed today.
const failed = new Set(r.health.filter((h) => h.status === 'falhou').map((h) => h.name))
rss.push(...prev.filter((x) => x.type === 'noticia' && failed.has(x.source.name)))
const entities = [...osm, ...rss].sort((a, b) => a.city.localeCompare(b.city) || a.type.localeCompare(b.type) || a.name.localeCompare(b.name))
if (!entities.length) { console.error('no entities collected, keeping previous files'); process.exit(1) }
writeFileSync('public/data/entities.json', JSON.stringify({ generated_at: new Date().toISOString(), entities }))
writeFileSync('public/data/health.json', JSON.stringify({ generated_at: new Date().toISOString(), sources: health }))
console.log('entities', entities.length, 'sources', health.map((h) => `${h.id}:${h.status}`).join(' '))
