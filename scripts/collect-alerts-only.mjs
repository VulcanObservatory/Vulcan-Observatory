// Coleta só os avisos do INMET e os alertas do CEMADEN e grava public/data/alerts.json.
// Roda de 3 em 3 horas pelo workflow collect-alerts.yml: o coletor diário é pesado (OSM, notícias,
// ANM, MPMG), mas aviso meteorológico muda no meio do dia e precisa aparecer rápido no site.
// O health.json continua sendo o carimbo da coleta diária; aqui não se mexe nele.
import { writeFileSync } from 'node:fs'
import { collectAlerts } from './collect-alerts.mjs'

const out = await collectAlerts()
writeFileSync('public/data/alerts.json', JSON.stringify(out))
const cem = out.cemaden?.alerts?.length ?? 0
console.log(`avisos: ${out.active.length} em vigor, ${out.upcoming.length} previstos, CEMADEN ${cem}${out.cemaden?.error ? ` (falhou: ${out.cemaden.error})` : ''}`)
