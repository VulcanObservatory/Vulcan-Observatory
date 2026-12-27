import { readFile } from 'node:fs/promises'
import { editalStatus, formatEditalDate, projectEditais } from '../utils/editais.mjs'

const source = JSON.parse(await readFile(new URL('../data/editais/fontes-oficiais.json', import.meta.url), 'utf8'))
const now = new Date()
const rows = projectEditais(source, [], now)
if (rows.length !== source.length) throw new Error('Catálogo inválido: revise links, datas, abrangências e duplicatas')

const originals = new Map()
const findings = new Map()
for (const row of rows) {
  const url = new URL(row.url_oficial)
  url.hash = ''
  originals.set(url.href, url.hostname)
}

async function check(url) {
  try {
    // Read a single response from the previously reviewed URL. Do not follow
    // redirects, load scripts or mistake an HTTP response for a verified edital.
    const response = await fetch(url, { redirect: 'manual', signal: AbortSignal.timeout(12_000), headers: { Range: 'bytes=0-1023', Accept: 'text/html, application/pdf, */*' } })
    await response.body?.cancel().catch(() => {})
    if (response.status >= 300 && response.status < 400) return `redireciona (${response.status}); conferir destino`
    if (response.status === 404 || response.status === 410) return `indisponível (${response.status}); procurar versão oficial`
    if (!(response.ok)) return `não pôde ser conferida por HTTP (${response.status})`
    return 'responde (datas e regulamentação não foram revalidadas)'
  } catch {
    return 'não pôde ser conferida por HTTP (rede ou tempo limite)'
  }
}

const urls = [...originals.keys()]
for (let i = 0; i < urls.length; i += 4) {
  await Promise.all(urls.slice(i, i + 4).map(async url => findings.set(url, await check(url))))
}
console.log('## Revisão automática do catálogo de editais')
console.log('O teste de HTTP não confirma abertura, valor, prazo nem retificação; não altera a data de verificação.')
console.log()
for (const row of rows) {
  const url = new URL(row.url_oficial)
  url.hash = ''
  console.log(`- ${url.hostname} (${formatEditalDate(row.verificado_em)}): ${editalStatus(row, now)}; ${findings.get(url.href)}`)
}
