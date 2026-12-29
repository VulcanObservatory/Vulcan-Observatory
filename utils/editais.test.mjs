import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { editalStatus, fold, formatEditalDate, localDay, projectEditais, sortEditais, validDate } from './editais.mjs'

const now = new Date('2026-12-27T02:59:00Z')
const cities = ['Poços de Caldas', 'Águas da Prata', 'Divinolândia']
const example = { titulo: 'Fomento comunitário', orgao: 'Prefeitura', url_oficial: 'https://example.org/editais/01', verificado_em: '2026-12-26', abertura: '2026-12-01', prazo: '2026-12-26', estado: 'MG', municipio: 'Poços de Caldas', modalidade: 'PNAB, fomento direto' }
const one = (patch = {}, at = now) => projectEditais([{ ...example, ...patch }], cities, at)[0]

test('validates real calendar dates and requires an offset for a deadline time', () => {
  for (const date of ['2026-02-30', '2026-12-3', '2026-13-01', '2026-12-26T24:00:00Z', '2026-12-26T14:00:00', '2026-12-26 14:00:00', '2026-12-26T14:00:00-15:00']) assert.equal(validDate(date), false, date)
  for (const date of ['2028-02-29', '2026-12-26', '2026-12-26T23:59:59.999-03:00']) assert.equal(validDate(date), true, date)
  assert.equal(localDay(now), '2026-12-26')
  assert.equal(formatEditalDate('2027-02-05T23:59:00-05:00'), '06/02/2027, 01:59 (Brasília)')
})

test('uses Brasília end of day for dates and exact instants for deadlines with times', () => {
  assert.equal(editalStatus(one(), now), 'aberto')
  assert.equal(editalStatus(one(), new Date('2026-12-27T03:00:00Z')), 'encerrado')
  const row = one({ prazo: '2026-12-26T18:00:00-03:00' })
  assert.equal(editalStatus(row, new Date('2026-12-26T21:00:00Z')), 'aberto')
  assert.equal(editalStatus(row, new Date('2026-12-26T21:00:01Z')), 'encerrado')
})

test('does not advertise as open when dates or current verification are missing', () => {
  assert.equal(editalStatus(one({ prazo: null }), now), 'conferir')
  assert.equal(editalStatus(one({ abertura: null }), now), 'conferir')
  assert.equal(editalStatus(one({ prazo: null, abertura: null, modalidade: 'Em fluxo contínuo' }), now), 'continuo')
  assert.equal(editalStatus(one({ prazo: null, modalidade: 'Em fluxo contínuo, suspenso' }), now), 'conferir')
  assert.equal(editalStatus(one({ abertura: '2027-01-05', prazo: '2027-02-15' }), now), 'previsto')
  assert.equal(editalStatus(one({ verificado_em: '2026-12-01', prazo: '2027-02-15' }), now), 'conferir')
  assert.equal(editalStatus(one({ verificado_em: '2026-12-01' }), new Date('2027-01-01T14:00:00Z')), 'encerrado')
})

test('refuses unknown geography, invalid ranges, missing publisher and unsafe links', () => {
  for (const patch of [{ prazo: '2026-12-99' }, { abertura: '2026-12-30' }, { orgao: '' }, { municipio: null, estado: 'RJ' }, { url_oficial: 'javascript:alert(1)' }, { url_oficial: 'https://user:pass@example.org' }, { verificado_em: '2026-12-27' }]) assert.equal(one(patch), undefined)
  assert.equal(one().scope, 'territorio')
  assert.equal(one({ municipio: 'Tapiratiba', estado: 'SP' }).scope, 'entorno')
  assert.equal(one({ municipio: null }).scope, 'mg-sp')
  assert.equal(one({ municipio: null, estado: null, abrangencia: 'Brasil' }).scope, 'brasil')
  assert.equal(one({ modalidade: 'Termo de colaboração com OSC, não PNAB' }).program, 'MROSC')
  assert.equal(fold('Águas da Prata'), 'aguas da prata')
})

test('deduplicates by official link and title without exposing raw fields or changing monetary units', () => {
  const input = [{ ...example, verificado_em: '2026-12-25' }, { ...example, url_oficial: example.url_oficial + '?utm_source=teste', private_notes: 'never publish', valor: { moeda: 'BRL', maximo: 123.45, unidade: 'projeto', notes: 'never publish' } }]
  const out = projectEditais(input, cities, now)
  assert.equal(out.length, 1)
  assert.equal(out[0].verificado_em, '2026-12-26')
  assert.equal(out[0].valor.maximo, 123.45)
  assert.equal(out[0].valor.unidade, 'projeto')
  assert.equal(JSON.stringify(out).includes('never publish'), false)
})

test('each curated row has the approved fields, dated provenance and valid geography', () => {
  const input = JSON.parse(readFileSync(new URL('../data/editais/fontes-oficiais.json', import.meta.url), 'utf8'))
  const allowed = new Set('titulo orgao url_oficial verificado_em abertura prazo estado municipio abrangencia modalidade valor'.split(' '))
  const amounts = new Set('moeda minimo maximo total fixo faixas unidade condicao'.split(' '))
  assert.ok(input.length > 0)
  for (const row of input) {
    assert.ok(Object.keys(row).every(k => allowed.has(k)))
    assert.ok(!row.valor || Object.keys(row.valor).every(k => amounts.has(k)))
  }
  const dates = input.map(r => r.verificado_em).sort()
  const asOf = new Date(`${dates.at(-1)}T15:00:00Z`)
  const out = projectEditais(input, cities, asOf)
  assert.equal(out.length, input.length)
  const sorted = out.map(row => ({ ...row, status: editalStatus(row, asOf) })).sort(sortEditais)
  assert.ok(sorted.some(row => row.status === 'aberto'))
  assert.ok(sorted.some(row => row.status === 'continuo'))
  assert.ok(sorted.some(row => row.program === 'PNAB' && row.status === 'encerrado'))
  assert.ok(sorted.some(row => row.program === 'MROSC' && row.scope === 'entorno'))
})
