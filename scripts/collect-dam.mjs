// ANM monthly mining-dam safety bulletin (PDF): discovers the newest published bulletin on the ANM
// index page, then extracts the dams in alert/emergency in the 7 municipalities.
import { execFileSync } from 'node:child_process'
import { writeFileSync, mkdirSync } from 'node:fs'
import { UA } from './lib.mjs'

const INDEX = 'https://www.gov.br/anm/pt-br/assuntos/barragens/boletim-de-barragens-de-mineracao'
const MESES = ['janeiro', 'fevereiro', 'marco', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro']
const MES_PT = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro']
const REGION = [['MG', 'CALDAS'], ['MG', 'POCOS DE CALDAS'], ['MG', 'ANDRADAS'], ['MG', 'SANTA RITA DE CALDAS'], ['MG', 'IBITIURA DE MINAS'], ['SP', 'AGUAS DA PRATA'], ['SP', 'SAO JOAO DA BOA VISTA']]
const norm = (s) => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toUpperCase().replace(/\s+/g, ' ').trim()

// Bulletins as ANM actually publishes them, newest first. The old code guessed the file name from the
// current month, so a bulletin published late or with a different slug was never found.
async function publishedBulletins() {
  const out = []
  try {
    const r = await fetch(INDEX, { headers: { 'user-agent': UA, accept: 'text/html,*/*' }, signal: AbortSignal.timeout(40000) })
    if (r.ok) {
      const html = await r.text()
      const seen = new Set()
      for (const m of html.matchAll(/href="([^"]*boletim-mensal-([a-zç]+)-(\d{4})\.pdf)"/gi)) {
        const mes = MES_PT.indexOf(m[2].toLowerCase())
        if (mes < 0) continue
        const key = `${m[3]}-${String(mes + 1).padStart(2, '0')}`
        if (seen.has(key)) continue
        seen.add(key)
        out.push({ key, mes, ano: +m[3], url: new URL(m[1], INDEX).href })
      }
      out.sort((a, b) => b.key.localeCompare(a.key))
    }
  } catch {}
  // Fallback: the four months before this one, in case the index page is unreachable.
  if (!out.length) {
    const now = new Date()
    for (let i = 0; i < 4; i++) {
      const d = new Date(now.getFullYear(), now.getMonth() - i, 1)
      out.push({ mes: d.getMonth(), ano: d.getFullYear(), url: `${INDEX}/boletim-mensal-${MESES[d.getMonth()]}-${d.getFullYear()}.pdf` })
    }
  }
  return out.slice(0, 4)
}

async function downloadPdf(url) {
  for (const headers of [{ 'user-agent': UA }, { 'user-agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36', accept: 'application/pdf,*/*' }]) {
    try {
      const res = await fetch(url, { headers, redirect: 'follow', signal: AbortSignal.timeout(60000) })
      if (!res.ok) continue
      const buf = Buffer.from(await res.arrayBuffer())
      if (buf.subarray(0, 5).toString() !== '%PDF-') continue
      return buf
    } catch {}
  }
  return null
}

export async function collectDam() {
  const tried = []
  for (const b of await publishedBulletins()) {
    const buf = await downloadPdf(b.url)
    if (!buf) { tried.push(`${b.url}: sem PDF`); continue }
    mkdirSync('/tmp/dam', { recursive: true })
    writeFileSync('/tmp/dam/b.pdf', buf)
    let txt = ''
    try { txt = execFileSync('pdftotext', ['-layout', '/tmp/dam/b.pdf', '-'], { encoding: 'utf8', maxBuffer: 1 << 26 }) } catch (e) { tried.push(`${b.url}: pdftotext ${e.message}`); continue }
    const upto = txt.match(/entre \d{2}\/\d{2}\/\d{4} e (\d{2})\/(\d{2})\/(\d{4})/)
    const cad = txt.match(/havia (\d[\d.]*) barragens de minera[cç][aã]o cadastradas/)
    const nat = txt.match(/existiam (\d+) barragens em situa[cç][aã]o de alerta ou emerg/)
    const dams = [], seen = new Set()
    for (const raw of txt.split('\n')) {
      const m = raw.match(/^(.*?)\s+(MG|SP)\s+(.+?)\s{2,}(N[ií]vel de (?:Alerta|Emerg[eê]ncia ?\d?))\s*$/)
      if (!m) continue
      const [, nm, uf, mun, lvl] = m
      if (!REGION.some(([u2, c]) => u2 === uf && c === norm(mun))) continue
      const name = nm.replace(/\s{2,}.*/, '').replace(/\s+INDUSTRIAS NUCLEARES.*/i, '').trim()
      const level = /Alerta/i.test(lvl) ? 'Alerta' : 'Emergência ' + (lvl.match(/\d/)?.[0] || '1')
      const key = name + uf + norm(mun)
      if (seen.has(key)) continue
      seen.add(key)
      dams.push({ name, uf, city: mun.trim().toLowerCase().replace(/(^|\s)\S/g, (c) => c.toUpperCase()), level, lvl: /Alerta/i.test(lvl) ? 1 : 2 })
    }
    if (!upto && !cad) { tried.push(`${b.url}: texto do boletim fora do padrao`); continue }
    return { generated_at: new Date().toISOString(), source: { name: `ANM, Boletim Mensal de Segurança de Barragens, ${MES_PT[b.mes]}/${b.ano}`, url: b.url }, data_until: upto ? `${upto[3]}-${upto[2]}-${upto[1]}` : null, registered: cad ? +cad[1].replace(/\./g, '') : null, national_alert_or_emergency: nat ? +nat[1] : null, region_dams: dams }
  }
  throw new Error(`nenhum boletim da ANM pode ser lido (${tried.join(' | ') || 'nenhum boletim publicado'})`)
}
if (process.argv[1]?.endsWith('collect-dam.mjs')) console.log(JSON.stringify(await collectDam(), null, 1))
