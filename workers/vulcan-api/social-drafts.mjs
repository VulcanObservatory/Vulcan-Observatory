// Fila privada de rascunhos de post — rotas do vulcan-api.
// Tabela: public.vulcan_social_drafts (migração 060). RLS ligada, sem política:
// só service_role lê e grava. Aqui o acesso é o mesmo sbJson(env, '/rest/v1/...') do resto da API.
//
// Formato que a página /automacoes/ lê (GET /api/admin/social-drafts):
//   { drafts: [ { id, worker, category, title_pt, caption_pt, state, images:[{url}],
//                 generated_at, title_en?, caption_en?, body_pt?, body_en?, slug?,
//                 sources:[{name,collected_at}], error? } ] }
// images[].url só é https público quando o rascunho já foi publicado; antes disso é a chave
// privada social-drafts/<id>/page-N.png e a página a mostra como "não publicada".

const STATES = new Set(['ready', 'failed', 'posted', 'discarded']);
const WORKERS = new Set(['barragens', 'avisos', 'noticias', 'boletim', 'jornal', 'instagram']);
const COLS = 'id,event_key,worker,category,title_pt,title_en,caption_pt,caption_en,slug,images,sources,state,error,generated_at,posted_at,posted_url,posted_by,channels';

const q = (v) => encodeURIComponent(String(v));

function shape(row, publicMedia) {
  const images = Array.isArray(row.images) ? row.images : [];
  return {
    id: row.id,
    worker: row.worker,
    category: row.category,
    title_pt: row.title_pt,
    caption_pt: row.caption_pt,
    state: row.state,
    images: images.map((im) => {
      const src = typeof im === 'string' ? im : (im && im.src) || '';
      const url = /^https:\/\//.test(src) ? src : (publicMedia ? publicMedia + '/' + src.replace(/^\/+/, '') : '');
      return { url, alt_pt: (im && im.alt_pt) || '', page: (im && im.page) || null, private: !/^https:\/\//.test(src) };
    }),
    generated_at: row.generated_at,
    ...(row.title_en ? { title_en: row.title_en } : {}),
    ...(row.caption_en ? { caption_en: row.caption_en } : {}),
    ...(row.slug ? { slug: row.slug } : {}),
    ...(row.sources ? { sources: row.sources } : {}),
    ...(row.error ? { error: row.error } : {}),
    ...(row.posted_at ? { posted_at: row.posted_at } : {}),
    ...(row.posted_url ? { posted_url: row.posted_url } : {}),
    ...(row.channels ? { channels: row.channels } : {}),
  };
}

export async function socialDrafts({ req, env, path, m, url, actor, json, err, readJson, sbJson, sbReady }) {
  if (path !== '/api/admin/social-drafts' && !path.startsWith('/api/admin/social-drafts/')) return null;
  if (!sbReady(env)) return err(503, 'not_configured');
  const media = (env.SITE_MEDIA_BASE || '').replace(/\/+$/, '');

  if (m === 'GET' && path === '/api/admin/social-drafts') {
    const state = url.searchParams.get('state');
    const worker = url.searchParams.get('worker');
    const limit = Math.min(Math.max(Number(url.searchParams.get('limit')) || 200, 1), 500);
    const parts = ['select=' + COLS, 'order=generated_at.desc', 'limit=' + limit];
    if (state && STATES.has(state)) parts.push('state=eq.' + q(state));
    if (worker && WORKERS.has(worker)) parts.push('worker=eq.' + q(worker));
    const rows = await sbJson(env, '/rest/v1/vulcan_social_drafts?' + parts.join('&'));
    const drafts = (rows || []).map((r) => shape(r, media));
    return json({ drafts, count: drafts.length });
  }

  // Mudança de estado pelo painel: marcar publicado/descartado, ou voltar para a fila.
  if ((m === 'PUT' || m === 'PATCH') && path.startsWith('/api/admin/social-drafts/')) {
    const id = decodeURIComponent(path.slice('/api/admin/social-drafts/'.length));
    if (!id || id.length > 200) return err(400, 'bad_id');
    const body = await readJson(req);
    const next = body && body.state;
    if (!STATES.has(next)) return err(400, 'bad_state');
    const patch = { state: next };
    if (next === 'posted') { patch.posted_at = new Date().toISOString(); patch.posted_by = actor; if (body.posted_url) patch.posted_url = String(body.posted_url).slice(0, 500); }
    if (body.error) patch.error = String(body.error).slice(0, 500);
    const rows = await sbJson(env, '/rest/v1/vulcan_social_drafts?id=eq.' + q(id) + '&select=' + COLS, {
      method: 'PATCH', headers: { prefer: 'return=representation' }, body: JSON.stringify(patch),
    });
    if (!rows || !rows.length) return err(404, 'not_found');
    return json({ draft: shape(rows[0], media) });
  }

  return err(405, 'method_not_allowed');
}
