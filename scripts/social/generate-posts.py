#!/usr/bin/env python3
"""Gerador de posts 3:4 (1080x1350) para o Instagram e a Rede do Vulcão.

Lê só o que o site já coleta em public/data (nada de rede, nada inventado):
  alerts.json        avisos do INMET (gravidade, janela, risco, orientação, cidades)
  dam-board.json     boletim mensal da ANM, barragens da região e nível
  entities.json      manchetes coletadas (Ministério Público, TCE, Justiça, licenciamento)
  institucional.json notícias de INB, ANSN, CNEN, LAPOC

Para cada evento publicável monta um post em HTML, fotografa com o Chrome headless
em 1080x1350 e grava PNG + legenda numa pasta de rascunhos, com índice.
Nada é publicado: o dono posta. A Rede do Vulcão só recebe quando --publish-rede
for passado E as variáveis REDE_API_URL/REDE_TOKEN existirem.

Uso:
  python3 scripts/social/generate-posts.py --list
  python3 scripts/social/generate-posts.py --date 2026-12-27 --force
  python3 scripts/social/generate-posts.py --only inmet,barragens --limit 2
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
import unicodedata
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import request as urlrequest

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "public" / "data"
FONTS = ROOT / "public" / "jornal" / "fonts"
OUT_DEFAULT = ROOT / "social-drafts"
BRT = timezone(timedelta(hours=-3))

INK = "#08080a"        # AMOLED
PAPER = "#efeae2"      # papel quente (só em pedaço de colagem)
ORANGE = "#ff4b1f"
YELLOW = "#ffd23f"
RED = "#e02b1d"
GREEN = "#37b06c"
GREY = "#8b857a"

# gravidade do INMET -> (cor, rótulo curto)
SEVERITY = {
    "Grande Perigo": (RED, "GRANDE PERIGO"),
    "Perigo": (ORANGE, "PERIGO"),
    "Perigo Potencial": (YELLOW, "PERIGO POTENCIAL"),
}
# nível da ANM -> cor
DAM_LEVEL = {"Emergência 2": RED, "Emergência 1": RED, "Emergência": RED, "Alerta": YELLOW, "Atenção": YELLOW}

MESES = ["JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ"]


# ----------------------------------------------------------------------------- util
def load(name):
    p = DATA / name
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def esc(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def slug(s, n=60):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:n] or "post"


def br_date(dt):
    return f"{dt.day:02d}/{dt.month:02d}"


def parse_dt(s):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except (TypeError, ValueError):
            continue
    return None


def days_between(a, b):
    if not a or not b:
        return None
    d = (b - a).total_seconds() / 86400
    return max(1, round(d))


def clean(t):
    return re.sub(r"\s+", " ", str(t or "")).strip()


# ------------------------------------------------------------------- textura de grão
def grain_png(size=170, seed=7):
    """Ruído PNG em base64 (mesma receita do Jornal: papel granulado, agora sobre AMOLED)."""
    rnd = random.Random(seed)
    rows = []
    for _ in range(size):
        row = bytearray([0])
        for _ in range(size):
            v = 255 if rnd.random() < 0.5 else 18
            a = int(rnd.random() * (30 if v > 100 else 46))
            row += bytes((v, v, v, a))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        c = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", c)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    return base64.b64encode(png).decode()


def torn_clip(seed, amp=1.0, step=3.2):
    """Borda rasgada (polígono em %), a mesma linguagem das páginas de colagem do Jornal."""
    rnd = random.Random(seed)

    def walk(a, b, reverse=False):
        pts, x = [], a
        while (x >= b) if reverse else (x <= b):
            pts.append(x)
            x += -step * (0.6 + rnd.random() * 0.8) if reverse else step * (0.6 + rnd.random() * 0.8)
        return pts

    pts = []
    for x in walk(0, 100):
        pts.append((x, rnd.random() * amp))
    for y in walk(0, 100):
        pts.append((100 - rnd.random() * amp, y))
    for x in walk(100, 0, reverse=True):
        pts.append((x, 100 - rnd.random() * amp))
    for y in walk(100, 0, reverse=True):
        pts.append((rnd.random() * amp, y))
    return "polygon(" + ",".join(f"{x:.1f}% {y:.1f}%" for x, y in pts) + ")"


# ------------------------------------------------------------------------ detecção
SITE = "https://vulcao.org"


def _cities_line(cities):
    cities = [c for c in cities or [] if c]
    if not cities:
        return ""
    if len(cities) == 1:
        return cities[0]
    return ", ".join(cities[:-1]) + " e " + cities[-1]


def detect_inmet(alert_data):
    """Um evento por aviso em vigor, com a gravidade no identificador: muda a gravidade, vira post novo."""
    out = []
    src = alert_data.get("source") or {}
    for a in alert_data.get("active") or []:
        sev = a.get("severity") or "Perigo Potencial"
        color, label = SEVERITY.get(sev, (ORANGE, sev.upper()))
        risks = [clean(r) for r in a.get("risks") or [] if clean(r)]
        lead = risks[0] if risks else ""
        instr = [clean(i) for i in a.get("instructions") or [] if clean(i)]
        start, end = parse_dt(a.get("start")), parse_dt(a.get("end"))
        cities = a.get("cities") or []
        numbers = [(str(len(cities)), "cidades do recorte")]
        total = a.get("municipalities_total")
        if total:
            numbers.append((f"{total:,}".replace(",", "."), "municípios no aviso"))
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*º?C\s*acima", lead)
        if m:
            numbers.append(("+" + m.group(1).replace(",", "."), "ºC acima da média"))
        else:
            h = re.search(r"entre\s*(\d+)\s*%\s*e\s*(\d+)\s*%", lead)
            if h:
                numbers.append((h.group(2) + "–" + h.group(1) + "%", "umidade relativa"))
        d = days_between(start, end)
        if d:
            numbers.append((str(d), "dias de aviso"))
        window = ""
        if start and end:
            window = f"{br_date(start)} {start:%H:%M} → {br_date(end)} {end:%H:%M}"
        out.append({
            "kind": "inmet",
            "key": f"inmet-{a.get('id')}-{slug(sev)}",
            "priority": 10,
            "kicker": label,
            "color": color,
            "headline": clean(a.get("condition") or "Aviso meteorológico").upper(),
            "lead": lead,
            "numbers": numbers[:3],
            "facts": [("Vigência", window), ("Orientação", instr[0] if instr else "")],
            "source": {"name": "INMET", "url": a.get("url") or "https://avisos.inmet.gov.br",
                       "display": "avisos.inmet.gov.br"},
            "side": "aviso inmet · vulcao.org",
            "link": SITE,
            "published_at": a.get("start"),
            "data": {"cities": cities, "severity": sev, "condition": a.get("condition"), "window": window,
                     "instructions": instr, "risks": risks, "alert_id": a.get("id"),
                     "municipalities_total": a.get("municipalities_total"),
                     "states_count": a.get("states_count"), "url": a.get("url")},
        })
    return out


def detect_barragens(dam):
    """Um evento por boletim/nível: muda o nível de uma barragem da região, vira post novo."""
    dams = dam.get("region_dams") or []
    if not dams:
        return []
    order = {"Emergência 2": 4, "Emergência 1": 3, "Emergência": 3, "Alerta": 2, "Atenção": 1}
    worst = max(dams, key=lambda d: order.get(d.get("level") or "", 0))
    level = worst.get("level") or "Alerta"
    color = DAM_LEVEL.get(level, ORANGE)
    names = [d.get("name") for d in dams if d.get("level") == level]
    src = dam.get("source") or {}
    numbers = [(str(len(dams)), "barragens na região"),
               (str(dam.get("national_alert_or_emergency", "")), "em alerta ou emergência no Brasil"),
               (str(dam.get("registered", "")), "cadastradas no país")]
    until = parse_dt(dam.get("data_until"))
    facts = [("Boletim", f"ANM, dados até {until.strftime('%d/%m/%Y') if until else dam.get('data_until', '')}"),
             ("Na região", " · ".join(f"{d.get('name').replace('Bacia Nestor Figueiredo - BNF', 'BNF').replace('BARRAGEM ', '')} {d.get('level')}"
                                      for d in dams))]
    return [{
        "kind": "barragens",
        "key": "anm-" + slug(dam.get("data_until", "")) + "-" + slug("-".join(sorted(f"{d.get('name')}{d.get('level')}" for d in dams))),
        "priority": 9,
        "kicker": level.upper(),
        "color": color,
        "headline": "BARRAGENS EM " + clean(worst.get("city") or "ALERTA").upper(),
        "lead": f"{_cities_line([n.replace('Bacia Nestor Figueiredo - BNF', 'Bacia Nestor Figueiredo (BNF)').replace('BARRAGEM ', '') for n in names])} "
                f"em {level.lower()}. O boletim da ANM acompanha cada barragem, mês a mês.",
        "numbers": numbers,
        "facts": facts,
        "source": {"name": "ANM, boletim mensal de barragens", "url": src.get("url") or "https://www.gov.br/anm/pt-br/assuntos/barragens",
                   "display": "gov.br/anm · barragens de mineração"},
        "side": "barragens · vulcao.org",
        "link": SITE,
        "published_at": dam.get("generated_at"),
        "data": {"dams": dams, "level": level, "data_until": dam.get("data_until")},
    }]


def _words(title):
    return {w for w in re.findall(r"[0-9a-z]{4,}", slug(title, 200).replace("-", " "))}


# Fonte oficial primária de cada assunto: o post cita o órgão, não o veículo que repercutiu.
# O órgão é reconhecido pela manchete (é o que o coletor guarda) e cada um tem seu portal público.
OFFICIAL = [
    (r"\bTJMG\b|tribunal de justi[çc]a", ("TJMG", "Tribunal de Justiça de Minas Gerais", "https://www.tjmg.jus.br")),
    (r"\bTCE\b|tribunal de contas", ("TCEMG", "Tribunal de Contas do Estado de Minas Gerais", "https://www.tce.mg.gov.br")),
    (r"\bMPMG\b|minist[ée]rio p[úu]blico|promotoria|a[çc][ãa]o civil", ("MPMG", "Ministério Público de Minas Gerais", "https://www.mpmg.mp.br")),
    (r"\bMPF\b|justi[çc]a federal|\bTRF\b", ("MPF", "Ministério Público Federal", "https://www.mpf.mp.br")),
    (r"\bANM\b|ag[êe]ncia nacional de minera[çc][ãa]o", ("ANM", "Agência Nacional de Mineração", "https://www.gov.br/anm")),
    (r"\bINMET\b", ("INMET", "Instituto Nacional de Meteorologia", "https://portal.inmet.gov.br")),
    (r"\bINB\b|ind[úu]strias nucleares", ("INB", "Indústrias Nucleares do Brasil", "https://www.inb.gov.br")),
    (r"\bCNEN\b", ("CNEN", "Comissão Nacional de Energia Nuclear", "https://www.gov.br/cnen")),
    (r"\bANSN\b", ("ANSN", "Autoridade Nacional de Segurança Nuclear", "https://www.gov.br/ansn")),
    (r"\bIBAMA\b", ("IBAMA", "Instituto Brasileiro do Meio Ambiente", "https://www.gov.br/ibama")),
    (r"\bSEMAD\b|\bCOPAM\b|\bSUPRAM\b|\bFEAM\b", ("SEMAD", "Secretaria de Meio Ambiente e Desenvolvimento Sustentável de MG", "https://semad.mg.gov.br")),
]


def primary_official(title, url=""):
    """Órgão por trás da notícia, pelo nome na manchete. Sem órgão reconhecido, devolve None."""
    t = title or ""
    for pat, info in OFFICIAL:
        if re.search(pat, t, re.I):
            return {"name": info[0], "full": info[1], "url": info[2]}
    return None


CONTROLE = re.compile(
    r"minist[ée]rio p[úu]blico|MPMG|MP-?MG|promotoria|a[çc][ãa]o civil|TCE|tribunal de contas|TJMG|justi[çc]a|liminar|"
    r"licenciamento|licen[çc]a|suspens|interdi[çc]|embargo|decis[ãa]o judicial", re.I)


RELEVANTE = re.compile(
    r"terra[s]? rara[s]?|minera|barrage|ur[âa]nio|nuclear|\bINB\b|\bANSN\b|\bCNEN\b|\bLAPOC\b|\bANM\b|"
    r"\b[áa]guas?\b|nascente|c[óo]rrego|\bbacias?\b|aqu[íi]fero|saneamento|copasa|"
    r"licencia|ambiental|desmatamento|rejeito|contamina|"
    r"chuva|temporal|deslizamento|alagamento|enchente|clima|calor|seca|queimada|inc[êe]ndio", re.I)


def detect_noticias(entities, max_age_days=21, today=None):
    """Manchete de órgão de controle (MP, TCE, Justiça) ou de licenciamento, dentro da janela."""
    today = today or datetime.now(BRT)
    out = []
    for e in entities.get("entities") or []:
        if e.get("type") != "noticia":
            continue
        title = clean(e.get("title") or e.get("name"))
        for _ in range(4):
            stripped = re.sub(r"^(?:NOT[ÍI]CIA|COMUNICADO)\s*[-–:]\s*", "", title, flags=re.I)
            if stripped == title:
                break
            title = stripped
        if not title:
            continue
        dt = parse_dt(e.get("published_at"))
        if dt and (today.replace(tzinfo=None) - dt.replace(tzinfo=None)).days > max_age_days:
            continue
        if re.search(r"previs[ãa]o do tempo", title, re.I):
            continue
        official = primary_official(title, e.get("url") or "")
        if re.search(r"minist[ée]rio p[úu]blico|MPMG|promotoria|a[çc][ãa]o civil", title, re.I):
            kicker, prio = "MINISTÉRIO PÚBLICO", 8
        elif re.search(r"TCE|tribunal de contas", title, re.I):
            kicker, prio = "TRIBUNAL DE CONTAS", 8
        elif re.search(r"TJMG|justi[çc]a|liminar|judicial", title, re.I):
            kicker, prio = "JUSTIÇA", 8
        elif re.search(CONTROLE, title):
            kicker, prio = "LICENCIAMENTO", 7
        else:
            kicker = official["name"] if official else "NOTÍCIA"
            prio = 6 if RELEVANTE.search(title) else 4
        city = e.get("city") or ""
        source = e.get("source") or {}
        numbers = []
        if dt:
            numbers.append((br_date(dt), "publicado"))
        if city:
            numbers.append((city, "cidade"))
        out.append({
            "kind": "noticia",
            "key": e.get("id") or "news-" + slug(title),
            "priority": prio,
            "kicker": kicker,
            "color": ORANGE if kicker != "MINISTÉRIO PÚBLICO" else YELLOW,
            "headline": title.upper(),
            "lead": "",
            "numbers": numbers[:2],
            "facts": [("Veículo", source.get("name") or ""), ("Data", dt.strftime("%d/%m/%Y") if dt else "")],
            # a fonte citada é o órgão; o veículo entra como "via"
            "source": ({"name": official["name"], "url": official["url"], "display": official["full"],
                        "official": official} if official else
                       {"name": source.get("name") or "imprensa", "url": e.get("url") or source.get("url") or "",
                        "display": re.sub(r"^https?://(www\.)?", "", e.get("url") or "").split("/")[0][:46]}),
            "via": {"name": source.get("name") or "", "url": e.get("url") or source.get("url") or "",
                    "display": re.sub(r"^https?://(www\.)?", "", e.get("url") or source.get("url") or "").split("/")[0][:46]},
            "side": "licenciamento · vulcao.org",
            "link": SITE,
            "published_at": e.get("published_at"),
            "data": {"city": city, "themes": e.get("temas") or [], "title": title,
                     "official": official, "via": source.get("name") or ""},
        })
    # o mesmo fato em cinco veículos vira um post só: fica a manchete mais nova
    out.sort(key=lambda x: str(x.get("published_at") or ""), reverse=True)
    kept = []
    for ev in out:
        words = _words(ev["headline"])
        dup = any(len(words & _words(k["headline"])) >= 0.5 * min(len(words), len(_words(k["headline"])))
                  for k in kept)
        if not dup:
            kept.append(ev)
    return kept


def detect_institucional(inst, max_age_days=14, today=None):
    """Notícia de INB, ANSN, CNEN, LAPOC (o que o site lê dos sites oficiais)."""
    today = today or datetime.now(BRT)
    out = []
    for it in inst.get("items") or []:
        dt = parse_dt(it.get("date"))
        if dt and (today.replace(tzinfo=None) - dt).days > max_age_days:
            continue
        out.append({
            "kind": "institucional",
            "key": it.get("id") or "inst-" + slug(it.get("title")),
            "priority": 5,
            "kicker": (it.get("org") or "ÓRGÃO OFICIAL").upper(),
            "color": GREEN,
            "headline": clean(it.get("title")).upper(),
            "lead": "",
            "numbers": [(br_date(dt), "publicado")] if dt else [],
            "facts": [("Órgão", it.get("org") or ""), ("Tema", it.get("topic") or "")],
            "source": {"name": it.get("org") or "órgão oficial", "url": it.get("url") or "",
                       "display": re.sub(r"^https?://(www\.)?", "", it.get("url") or "").split("/")[0][:46]},
            "side": "registro oficial · vulcao.org",
            "link": SITE,
            "published_at": it.get("date"),
            "data": {},
        })
    return out


def collect_events(only=None, max_age_days=21, today=None):
    events = []
    events += detect_inmet(load("alerts.json"))
    events += detect_barragens(load("dam-board.json"))
    events += detect_dam_changes(_registry())
    events += detect_noticias(load("entities.json"), max_age_days=max_age_days, today=today)
    events += detect_institucional(load("institucional.json"), today=today)
    if only:
        want = {s.strip() for s in only.split(",") if s.strip()}
        events = [e for e in events if e["kind"] in want]
    events.sort(key=lambda e: (-e["priority"], str(e.get("published_at") or "")))
    return events


# ------------------------------------------------------------------------ visual
def font_css():
    """Fontes do próprio site (as do Jornal), embutidas: o PNG sai igual em qualquer máquina."""
    faces = [("Anton", "anton.woff2", "normal", "400"),
             ("Instrument Serif", "instrument-serif.woff2", "normal", "400"),
             ("Instrument Serif", "instrument-serif-italic.woff2", "italic", "400"),
             ("Inter Tight", "inter-tight-var.woff2", "normal", "100 900")]
    out = []
    for fam, fn, style, weight in faces:
        p = FONTS / fn
        if not p.exists():
            continue
        b64 = base64.b64encode(p.read_bytes()).decode()
        out.append(f"@font-face{{font-family:'{fam}';font-style:{style};font-weight:{weight};"
                   f"font-display:block;src:url(data:font/woff2;base64,{b64}) format('woff2')}}")
    return "".join(out)


def wolf_svg(color=ORANGE, width=46):
    p = ROOT / "public" / "icons" / "wolf.svg"
    if not p.exists():
        return ""
    s = p.read_text(encoding="utf-8")
    s = re.sub(r'fill="#[0-9a-fA-F]{3,6}"', f'fill="{color}"', s, count=1)
    s = re.sub(r"<svg[^>]*>", f'<svg viewBox="0 0 1536 1379" xmlns="http://www.w3.org/2000/svg" style="width:{width}px;height:auto;display:block" aria-hidden="true">', s, count=1)
    return s


def head_size(text, width=916, max_h=360):
    """Maior corpo de Anton que cabe no bloco: altura reservada E a palavra mais longa na largura."""
    n = len(text) or 1
    longest = max((len(w) for w in re.split(r"\s+", text) if w), default=1)
    for s in (176, 158, 142, 126, 112, 98, 86, 76, 66, 58, 50, 44, 38):
        per_line = max(1, int(width / (0.50 * s)))
        lines = -(-n // per_line)
        # Anton é estreita, mas maiúscula larga passa de 0,56 em: a palavra maior manda.
        if longest * 0.56 * s > width:
            continue
        if lines * 0.96 * s <= max_h:
            return s, lines
    return 38, 9


JS_CHECK = """
<script>
(function(){
  function measure(){
    var b=document.querySelector('.body')||document.querySelector('.dbody'), f=document.querySelector('.foot');
    var bb=b.getBoundingClientRect(), fb=f.getBoundingClientRect();
    var kids=[].slice.call(b.children).map(function(k){return k.getBoundingClientRect()});
    var bad=[];
    if (b.scrollHeight > b.clientHeight+14) bad.push('alto+'+(b.scrollHeight-b.clientHeight));
    if (bb.bottom > fb.top-6) bad.push('pe');
    kids.forEach(function(k,i){ if (k.bottom > bb.bottom+1) bad.push('fora'+i) });
    kids.forEach(function(k,i){ if (k.right > bb.right+2 || k.left < bb.left-2) bad.push('larg'+i) });
    var h=document.querySelector('.head');
    if (h && h.scrollWidth > h.clientWidth+2) bad.push('titulo-largo');
    for (var i=0;i<kids.length-1;i++){ if (kids[i].bottom > kids[i+1].top+2) bad.push('encosta'+i) }
    document.documentElement.setAttribute('data-layout', bad.length? 'overflow:'+bad.join('|') : 'ok');
  }
  window.addEventListener('load', measure);
  if (document.fonts && document.fonts.ready) { document.fonts.ready.then(measure) }
})();
</script>
"""


GRAIN = grain_png()


# ------------------------------------------------------------------- posts (páginas)
PAGE_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{background:#08080a}
.canvas{position:relative;width:1080px;height:1350px;overflow:hidden;background:#08080a;color:#efeae2;
  font-family:'Inter Tight',sans-serif;-webkit-font-smoothing:antialiased}
.photo{position:absolute;inset:0;overflow:hidden;background:#0d0d10}
.photo img{width:100%;height:100%;object-fit:cover;filter:grayscale(1) contrast(1.22) brightness(.92)}
.photo::after{content:'';position:absolute;inset:0;background:var(--ac,#ff4b1f);mix-blend-mode:multiply;opacity:.3}
.topfade{position:absolute;left:0;right:0;top:0;height:300px;z-index:3;background:linear-gradient(180deg,rgba(8,8,10,.78),rgba(8,8,10,0))}
.scrim{position:absolute;inset:0;z-index:2;background:linear-gradient(180deg,rgba(8,8,10,.10) 0%,rgba(8,8,10,.28) 38%,
  rgba(8,8,10,.80) 58%,#08080a 70%,#08080a 100%)}
.scrim.deep{background:linear-gradient(180deg,rgba(8,8,10,.62) 0%,rgba(8,8,10,.90) 30%,#08080a 54%,#08080a 100%)}
.grain{position:absolute;inset:0;background-repeat:repeat;background-size:170px 170px;mix-blend-mode:overlay;opacity:.62;z-index:60;pointer-events:none}
.hatch{position:absolute;left:0;right:0;top:0;height:340px;z-index:4;opacity:.2;
  background-image:repeating-linear-gradient(135deg,rgba(239,234,226,.55) 0 1px,transparent 1px 7px);
  -webkit-mask-image:linear-gradient(180deg,#000,rgba(0,0,0,0));mask-image:linear-gradient(180deg,#000,rgba(0,0,0,0))}
.noise2{position:absolute;inset:0;z-index:58;pointer-events:none;mix-blend-mode:overlay;opacity:.42;
  background-repeat:repeat;background-size:420px 420px}
.dots{position:absolute;right:-40px;top:120px;width:380px;height:380px;z-index:5;opacity:.22;transform:rotate(8deg);
  background-image:radial-gradient(rgba(239,234,226,.9) 1.6px,transparent 1.7px);background-size:13px 13px;
  -webkit-mask-image:radial-gradient(circle at 50% 50%,#000 30%,transparent 68%);mask-image:radial-gradient(circle at 50% 50%,#000 30%,transparent 68%)}
.ticks i{position:absolute;width:26px;height:26px;border:2px solid rgba(239,234,226,.5);z-index:32}
.ticks i:nth-child(1){left:26px;top:26px;border-right:0;border-bottom:0}
.ticks i:nth-child(2){right:26px;top:26px;border-left:0;border-bottom:0}
.ticks i:nth-child(3){left:26px;bottom:26px;border-right:0;border-top:0}
.ticks i:nth-child(4){right:26px;bottom:26px;border-left:0;border-top:0}
.tape{position:absolute;z-index:33;height:40px;width:250px;background:rgba(239,234,226,.13);
  border-left:1px solid rgba(239,234,226,.24);border-right:1px solid rgba(239,234,226,.24);
  box-shadow:0 6px 22px rgba(0,0,0,.45)}
.stick{position:absolute;z-index:34;font-family:'Anton',Impact,sans-serif;font-size:19px;line-height:1;letter-spacing:.06em;
  text-transform:uppercase;padding:11px 15px 7px;box-shadow:5px 7px 0 rgba(0,0,0,.55);white-space:nowrap}
.stick.ink{background:#efeae2;color:#0b0b0d;transform-origin:50% 50%}
.stick.acc{background:var(--ac,#ff4b1f);color:#0b0b0d;transform-origin:50% 50%}
.splat{position:absolute;left:-120px;top:44%;width:520px;height:420px;z-index:5;opacity:.3;pointer-events:none;
  background:radial-gradient(closest-side at 42% 46%,var(--ac,#ff4b1f) 0%,var(--ac,#ff4b1f) 46%,transparent 72%);
  filter:blur(6px) saturate(1.1);mix-blend-mode:multiply;transform:rotate(-6deg)}
.gl{color:#8b857a;font-weight:600;font-size:12.5px;letter-spacing:.02em;text-transform:none}

/* ---- cabeçalho: marca + masthead BOLETIM ---- */
.top{position:absolute;left:68px;right:68px;top:44px;display:flex;align-items:center;gap:17px;z-index:30}
.brand{display:flex;align-items:center;gap:11px}
.brand svg{width:34px;height:auto;display:block;filter:drop-shadow(0 2px 10px rgba(0,0,0,.6))}
.brand .n{font:800 14px/1.18 'Inter Tight';letter-spacing:.15em;text-transform:uppercase;text-shadow:0 2px 12px rgba(0,0,0,.7)}
.mrule{width:1px;height:33px;background:rgba(239,234,226,.34)}
.mast b{display:block;font-family:'Anton',Impact,sans-serif;font-size:28px;line-height:1;letter-spacing:.12em;text-transform:uppercase}
.mast span{display:block;margin-top:6px;font:800 11px/1 'Inter Tight';letter-spacing:.2em;text-transform:uppercase;color:#b7b0a4}
.tag{margin-left:auto;font:800 12.5px/1 'Inter Tight';letter-spacing:.18em;color:#efeae2;
  border:1px solid rgba(239,234,226,.45);border-radius:999px;padding:9px 13px 8px}
.toprule{position:absolute;left:68px;right:68px;top:116px;height:1px;background:rgba(239,234,226,.26);z-index:30}
.band{position:absolute;left:68px;right:68px;top:116px;height:6px;background:var(--ac,#ff4b1f);z-index:31}

/* ---- capa ---- */
.body{position:absolute;left:68px;right:68px;bottom:172px;display:flex;flex-direction:column;align-items:flex-start;z-index:30}
.kick{display:flex;align-items:center;gap:13px;margin-bottom:20px;flex-wrap:wrap}
.pill{background:var(--ac,#ff4b1f);color:#08080a;font-family:'Anton',Impact,sans-serif;font-size:22px;
  line-height:1;padding:10px 16px 6px;text-transform:uppercase;letter-spacing:.02em}
.where{font:800 14.5px/1.3 'Inter Tight';letter-spacing:.17em;text-transform:uppercase;color:#d6cfc2}
.head{font-family:'Anton',Impact,sans-serif;text-transform:uppercase;line-height:1.1;letter-spacing:-.012em;
  text-wrap:balance;text-shadow:0 4px 34px rgba(0,0,0,.6)}
.head .acc{color:var(--ac,#ff4b1f)}
.rail{display:flex;align-items:stretch;width:100%;margin-top:24px;border-top:1px solid rgba(239,234,226,.22);
  border-bottom:1px solid rgba(239,234,226,.22)}
.rail .cell{flex:1;padding:13px 0 12px;display:flex;flex-direction:column;gap:7px}
.rail .cell.wide{flex:1.6}
.rail .cell+.cell{border-left:1px solid rgba(239,234,226,.18);padding-left:20px}
.rail .k{font:800 11px/1 'Inter Tight';letter-spacing:.2em;text-transform:uppercase;color:#8b857a}
.rail .v{font:700 18px/1.22 'Inter Tight';color:#efeae2}
.chips{display:flex;flex-wrap:wrap;gap:7px;margin-top:16px}
.chip{font:700 13.5px/1 'Inter Tight';letter-spacing:.03em;color:#d6cfc2;border:1px solid rgba(239,234,226,.3);
  border-radius:999px;padding:8px 12px 7px}
.deck{font-family:'Instrument Serif',Georgia,serif;font-style:italic;font-size:29px;line-height:1.22;color:#ded8cc;
  margin-top:15px;max-width:900px}
.sub{margin-top:16px;font:700 17px/1.45 'Inter Tight';letter-spacing:.1em;text-transform:uppercase;color:#cfc8bb;max-width:940px}
.sub b{color:#efeae2;font-weight:800}

/* ---- páginas de dados ---- */
.dbody{position:absolute;left:68px;right:68px;top:180px;bottom:166px;display:flex;flex-direction:column;z-index:30}
.dkick{font:800 15px/1.3 'Inter Tight';letter-spacing:.22em;text-transform:uppercase;color:var(--ac,#ff4b1f)}
.dtitle{font-family:'Anton',Impact,sans-serif;font-size:58px;line-height:1.04;text-transform:uppercase;margin-top:12px;letter-spacing:-.01em}
.dtitle .acc{color:var(--ac,#ff4b1f)}
.dnote{margin-top:18px;font:700 13.5px/1.45 'Inter Tight';letter-spacing:.09em;text-transform:uppercase;color:#8b857a}
.dnote b{color:#cfc8bb}
.dmid{margin-top:26px;font:700 25px/1.38 'Inter Tight';color:#cfc8bb;max-width:760px}
.dmid b{color:#efeae2;font-weight:800}
.dmid .acc{color:var(--ac,#ff4b1f)}

/* ficha de cada barragem */
.dams{margin:auto 0;display:flex;flex-direction:column}
.dam{padding:17px 0 15px;border-top:1px solid rgba(239,234,226,.2)}
.dam:last-child{border-bottom:1px solid rgba(239,234,226,.2)}
.dam .hd{display:flex;align-items:center;gap:14px}
.dam .lv{flex:0 0 auto;font:800 11.5px/1 'Inter Tight';letter-spacing:.13em;text-transform:uppercase;
  padding:8px 11px 7px;border-radius:999px;color:#08080a}
.dam .nm{font-family:'Anton',Impact,sans-serif;font-size:31px;line-height:1.12;text-transform:uppercase;letter-spacing:-.005em}
.dam .fx{margin-top:9px;font:600 15px/1.5 'Inter Tight';color:#c8c1b4}
.dam .fx b{color:#efeae2;font-weight:800}
.dam .fx .sep{color:#6f6a61;padding:0 5px}

/* ficha em duas colunas: barragens à esquerda, cartões de colagem (CRI/DPA) à direita */
.dcols{display:flex;gap:26px;margin:auto 0;align-items:center}
.dcolL{flex:1 1 auto;min-width:0}
.dcolL .dams{margin:0}
.dcolL .dam{padding:26px 0 24px}
.dcolR{flex:0 0 318px;display:flex;flex-direction:column;gap:22px;padding-right:6px}
.sgc{position:relative;background:#08080a;border:2px solid #efeae2;padding:15px 16px 14px;
  box-shadow:11px 11px 0 var(--ac,#ff4b1f);transform:rotate(-3deg)}
.sgc:before{content:'';position:absolute;left:50%;top:-12px;width:92px;height:21px;
  background:rgba(239,234,226,.24);transform:translateX(-50%) rotate(-4deg)}
.sgc:after{content:'';position:absolute;inset:0;pointer-events:none;
  background-image:repeating-linear-gradient(135deg,rgba(255,255,255,.055) 0 2px,transparent 2px 6px)}
.sgc .sg{font-family:'Anton',Impact,sans-serif;font-size:54px;line-height:.84;letter-spacing:-.01em;color:#efeae2}
.sgc .sn{font:800 10.5px/1.25 'Inter Tight';letter-spacing:.17em;text-transform:uppercase;color:var(--ac,#ff4b1f);margin-top:7px}
.sgc .sp{font:700 15.5px/1.28 'Inter Tight';color:#efeae2;margin-top:9px}
.sgc .ss{margin-top:11px;display:flex;gap:6px;flex-wrap:wrap}
.sgc .ss i{font:800 10px/1 'Inter Tight';letter-spacing:.11em;text-transform:uppercase;font-style:normal;
  padding:5px 7px 4px;border:1px solid rgba(239,234,226,.45);color:#cfc8bb}
.sgc.alt{background:var(--ac,#ff4b1f);border-color:#08080a;box-shadow:11px 11px 0 #efeae2;transform:rotate(2.6deg)}
.sgc.alt .sg,.sgc.alt .sp{color:#08080a}
.sgc.alt .sn{color:#08080a;opacity:.72}
.sgc.alt .ss i{border-color:rgba(8,8,10,.45);color:#08080a}

/* faixa de adesivos no pé da página: preenche o vazio com dado, em colagem */
.chband{margin-top:auto;padding-top:22px;width:100%}
.chk{font:800 10.5px/1.2 'Inter Tight';letter-spacing:.2em;text-transform:uppercase;color:#8b857a;margin-bottom:11px}
.chrow{display:flex;flex-wrap:wrap;gap:10px}
.chb{font:800 12.5px/1 'Inter Tight';letter-spacing:.1em;text-transform:uppercase;
  padding:10px 12px 9px;background:#08080a;border:1.5px solid #efeae2;color:#efeae2;box-shadow:5px 5px 0 var(--ac,#ff4b1f)}
.chb:nth-child(2n){background:var(--ac,#ff4b1f);border-color:#08080a;color:#08080a;box-shadow:5px 5px 0 #efeae2}
.chb b{font-weight:800}

/* linhas de "mudou": de um nível para outro, com seta */
.chg{display:flex;align-items:flex-start;gap:14px;padding:13px 0;border-top:1px solid rgba(239,234,226,.2)}
.chg:last-child{border-bottom:1px solid rgba(239,234,226,.2)}
.chg .nm{font-family:'Anton',Impact,sans-serif;font-size:26px;line-height:1.14;text-transform:uppercase;letter-spacing:-.005em}
.chg .sub{font:600 12px/1.4 'Inter Tight';letter-spacing:.06em;color:#8b857a;margin-top:4px}
.chg .to{margin-left:auto;display:flex;align-items:center;gap:9px;white-space:nowrap;font:800 11.5px/1 'Inter Tight';
  letter-spacing:.12em;text-transform:uppercase}
.chg .from{color:#8b857a}
.chg .arw{color:#6f6a61;font-size:15px}
.chg .now{padding:7px 9px 6px;border-radius:999px;color:#08080a}
.chg .now.dir-up{background:#ff4b1f;color:#08080a}
.chg .now.dir-down{background:#8fbf3f;color:#08080a}
.chg .now.dir-same{background:#4a4a4a;color:#efeae2}
.chg .dir-up{color:#ff4b1f}

/* escala dos níveis, didática */
.scale{display:flex;gap:12px;margin-top:18px}
.scale .s{flex:1;border:1.5px solid #efeae2;padding:12px 13px 11px;background:#08080a}
.scale .s .n{font-family:'Anton',Impact,sans-serif;font-size:44px;line-height:.9;color:#efeae2}
.scale .s .t{font:800 10.5px/1.25 'Inter Tight';letter-spacing:.15em;text-transform:uppercase;color:#cfc8bb;margin-top:7px}
.scale .s.s1{border-color:#f0c419;box-shadow:6px 6px 0 rgba(240,196,25,.35)}
.scale .s.s2{border-color:#ff8c1f;box-shadow:6px 6px 0 rgba(255,140,31,.35)}
.scale .s.s3{border-color:#ff4b1f;box-shadow:6px 6px 0 rgba(255,75,31,.4)}

/* cartão de colagem com lista (onde estão as barragens) */
.sgc .sl{display:flex;justify-content:space-between;gap:10px;font:800 13px/1.62 'Inter Tight';
  letter-spacing:.08em;text-transform:uppercase;color:#cfc8bb;border-bottom:1px solid rgba(239,234,226,.16);padding:3px 0}
.sgc .sl:last-child{border-bottom:0}
.sgc .sl b{color:#efeae2}
.sgc.alt .sl{color:#08080a;border-color:rgba(8,8,10,.22)}
.sgc.alt .sl b{color:#08080a}
.natrow{display:flex;align-items:flex-start;justify-content:space-between;gap:24px;width:100%;margin-top:auto;padding-top:10px}
.natrow .natcard{flex:0 0 300px;margin-top:6px}

/* nada de texto saindo da arte: palavra longa quebra em vez de vazar */
.head{max-width:100%;overflow-wrap:break-word;hyphens:auto}
.dtitle,.dam .nm,.row .nm,.sgc .sp,.def .t,.def .d,.biglab,.rail .v,.chip{overflow-wrap:anywhere}

/* lista (top 10 / outras) */
.rows{margin:auto 0;display:flex;flex-direction:column}
.rows.tight .row{padding:7px 0}
.rows.spread .row{padding:15px 0}
.rows.tight.spread .row{padding:11px 0}
.rows.tight .row .nm{font-size:22px}
.rows.tight .row .sub2{font-size:11.5px;margin-top:3px}
.row{display:flex;align-items:center;gap:13px;padding:10px 0;border-top:1px solid rgba(239,234,226,.18)}
.row:last-child{border-bottom:1px solid rgba(239,234,226,.18)}
.row .rk{flex:0 0 40px;font-family:'Anton',Impact,sans-serif;font-size:23px;color:#6f6a61;line-height:1}
.row .nm{font-family:'Anton',Impact,sans-serif;font-size:25px;line-height:1.16;text-transform:uppercase;letter-spacing:-.005em}
.row .mt{margin-left:auto;text-align:right;white-space:nowrap;font:700 12px/1.3 'Inter Tight';letter-spacing:.12em;text-transform:uppercase;color:#9a938a}
.row .dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;vertical-align:middle}
.row .sub2{display:block;font:600 12px/1.4 'Inter Tight';letter-spacing:.07em;color:#8b857a;margin-top:5px;text-transform:none}
.dmerow{display:flex;gap:26px;margin-top:14px;flex-wrap:wrap}
.dmerow .r{display:flex;flex-direction:column;gap:4px}
.dmerow .n{font:800 12px/1.2 'Inter Tight';letter-spacing:.16em;text-transform:uppercase;color:#8b857a}
.dmerow .v{font-family:'Anton',Impact,sans-serif;font-size:26px;line-height:1;color:#efeae2}
.dmerow .v b{color:var(--ac,#ff4b1f)}
.urgent{position:absolute;left:56px;top:142px;z-index:35;width:540px}
.urgent .uh{display:inline-block;background:#efeae2;color:#0b0b0d;font-family:'Anton',Impact,sans-serif;font-size:16px;
  letter-spacing:.06em;text-transform:uppercase;padding:8px 12px 5px;transform:rotate(-2.4deg);box-shadow:4px 5px 0 rgba(0,0,0,.55)}
.ugrid{display:flex;gap:11px;margin-top:13px}
.ucard{width:166px;background:#efeae2;color:#0b0b0d;padding:7px 7px 9px;box-shadow:6px 8px 0 rgba(0,0,0,.5)}
.upic{height:118px;background-size:cover;background-position:center;filter:grayscale(1) contrast(1.15) brightness(.95)}
.uname{font-family:'Anton',Impact,sans-serif;font-size:15px;line-height:1;margin-top:7px;text-transform:uppercase}
.umeta{font:700 9.5px/1.35 'Inter Tight';letter-spacing:.07em;text-transform:uppercase;margin-top:4px;color:#33322f}
.where2{margin-top:20px;border-top:1px solid rgba(239,234,226,.2);padding-top:15px;display:flex;flex-direction:column;gap:9px;
  font:700 14px/1.4 'Inter Tight';color:#cfc8bb}
.where2 .k{display:inline-block;min-width:150px;font:800 10.5px/1 'Inter Tight';letter-spacing:.17em;text-transform:uppercase;color:#8b857a}
.row .nm{min-width:0;flex:1 1 auto}
.row .mt{flex:0 0 auto}
.row.hi .nm{color:#efeae2}

/* quadro nacional */
.bignum{font-family:'Anton',Impact,sans-serif;font-size:290px;line-height:.8;letter-spacing:-.02em;color:var(--ac,#ff4b1f);margin-top:0}
.biglab{font-family:'Anton',Impact,sans-serif;font-size:52px;line-height:1.08;text-transform:uppercase;margin-top:16px;max-width:860px}
.bigbreak{display:flex;gap:26px;margin-top:22px;padding-top:18px;border-top:1px solid rgba(239,234,226,.22)}
.bigbreak .c{display:flex;flex-direction:column;gap:6px}
.bigbreak .v{font-family:'Anton',Impact,sans-serif;font-size:40px;line-height:1}
.bigbreak .k{font:800 10.5px/1.25 'Inter Tight';letter-spacing:.16em;text-transform:uppercase;color:#8b857a}
.bigsrc{margin-top:9px;font:800 10.5px/1.2 'Inter Tight';letter-spacing:.19em;text-transform:uppercase;color:#8b857a}
.bignote{margin-top:14px;font:700 17px/1.5 'Inter Tight';letter-spacing:.05em;color:#cfc8bb;max-width:860px}
.bignote b{color:#efeae2}

/* legenda */
.defs{margin:auto 0;display:flex;flex-direction:column}
.def{display:flex;gap:16px;padding:17px 0;border-top:1px solid rgba(239,234,226,.18)}
.def:last-child{border-bottom:1px solid rgba(239,234,226,.18)}
.def .t{flex:0 0 232px;font:800 13px/1.35 'Inter Tight';letter-spacing:.14em;text-transform:uppercase;color:#efeae2}
.def .d{font:600 15.5px/1.55 'Inter Tight';color:#b9b2a6}

/* ---- pé ---- */
.foot{position:absolute;left:68px;right:68px;bottom:42px;z-index:30;border-top:1px solid rgba(239,234,226,.22);
  padding-top:13px;display:flex;justify-content:space-between;gap:24px;font:600 13px/1.5 'Inter Tight';color:#9a938a}
.foot b{color:#cfc8bb;font-weight:700}
.foot .r{text-align:right;white-space:nowrap;color:#b7b0a4}
"""


def site_photo(rel, credit, pos="center"):
    p = ROOT / "public" / "img" / rel
    return {"path": p, "credit": credit, "pos": pos} if p.exists() else None


def og_image(url, cache_dir, key, credit):
    """og:image da página da fonte, guardada em cache local."""
    import hashlib
    from urllib import error as urlerror
    if not (url or "").startswith("http"):
        return None
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    k = hashlib.sha1((key + "|" + url).encode()).hexdigest()[:16]
    hit = sorted(cache_dir.glob(k + ".*"))
    if hit:
        return {"path": hit[0], "credit": credit}
    ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
    try:
        req = urlrequest.Request(url, headers={"user-agent": ua})
        with urlrequest.urlopen(req, timeout=20) as r:
            html = r.read(500000).decode("utf-8", "ignore")
        m = (re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)', html, re.I)
             or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)', html, re.I))
        if not m:
            return None
        img_url = m.group(1).replace("&amp;", "&")
        if img_url.startswith("//"):
            img_url = "https:" + img_url
        if img_url.startswith("http://"):
            img_url = "https://" + img_url[7:]
        ext = ".png" if ".png" in img_url.lower() else ".jpg"
        out = cache_dir / (k + ext)
        req2 = urlrequest.Request(img_url, headers={"user-agent": ua, "referer": url})
        with urlrequest.urlopen(req2, timeout=25) as r2:
            data = r2.read(8_000_000)
        if len(data) > 12000:
            out.write_bytes(data)
            return {"path": out, "credit": credit}
    except (urlerror.URLError, urlerror.HTTPError, TimeoutError, OSError, ValueError):
        return None
    return None


def fetch_photo(ev, cache_dir):
    """Foto do tema: a da matéria quando existe; senão uma foto do acervo do próprio site."""
    kind = ev["kind"]
    if kind in ("noticia", "institucional"):
        p = og_image(ev["source"].get("url"), cache_dir, ev["key"], "Foto: " + ev["source"]["name"])
        if p:
            return p
    if kind == "barragens":
        for it in (load("institucional.json").get("items") or []):
            if re.search(r"barragem|D4", it.get("title") or "", re.I) and it.get("url"):
                p = og_image(it["url"], cache_dir, ev["key"], "Foto: " + (it.get("org") or "INB"))
                if p:
                    return p
        return site_photo("agua-nao-de-minerio.webp", "Foto: acervo do Observatório", pos="30% center")
    return site_photo("cities/pocos-de-caldas.webp", "Foto: acervo do Observatório", pos="center 42%")


def map_tile(lat, lon, cache_dir, z=10):
    """Textura do lugar: tile do OpenStreetMap no ponto da barragem (sem foto pública, é o mapa que entra)."""
    import math
    if lat is None or lon is None:
        return None
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n)
    out = cache_dir / f"osm-{z}-{x}-{y}.png"
    if out.exists():
        return {"path": out, "credit": "Mapa: © OpenStreetMap"}
    try:
        req = urlrequest.Request(f"https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                                 headers={"user-agent": "vulcan-observatory/1.0 (posts do Observatorio do Vulcao)"})
        with urlrequest.urlopen(req, timeout=20) as r:
            data = r.read(500000)
        if len(data) > 1000:
            out.write_bytes(data)
            return {"path": out, "credit": "Mapa: © OpenStreetMap"}
    except Exception:
        return None
    return None


def mpmg_photo(url, cache_dir, key):
    """Foto oficial da barragem na página do MPMG (quando a rede deixa)."""
    import hashlib
    if not (url or "").startswith("http"):
        return None
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    k = hashlib.sha1(("mpmg|" + key).encode()).hexdigest()[:16]
    hit = sorted(cache_dir.glob(k + ".*"))
    if hit:
        return {"path": hit[0], "credit": "Foto: MPMG"}
    try:
        req = urlrequest.Request(url, headers={"user-agent": "Mozilla/5.0"})
        with urlrequest.urlopen(req, timeout=8) as r:
            html = r.read(400000).decode("utf-8", "ignore")
        m = re.search(r'<img[^>]+src="([^"]*(?:uploads)[^"]*\.(?:webp|jpg|jpeg|png))"', html, re.I)
        if not m:
            return None
        img = m.group(1)
        if img.startswith("//"):
            img = "https:" + img
        ext = ".png" if ".png" in img.lower() else (".webp" if ".webp" in img.lower() else ".jpg")
        out = cache_dir / (k + ext)
        req2 = urlrequest.Request(img, headers={"user-agent": "Mozilla/5.0", "referer": url})
        with urlrequest.urlopen(req2, timeout=12) as r2:
            data = r2.read(6_000_000)
        if len(data) > 8000:
            out.write_bytes(data)
            return {"path": out, "credit": "Foto: MPMG"}
    except Exception:
        return None
    return None


def _head_html(text, color_word=True):
    words = text.split()
    if color_word and len(words) > 1:
        return esc(" ".join(words[:-1])) + ' <span class="acc">' + esc(words[-1]) + "</span>"
    return '<span class="acc">' + esc(text) + "</span>"


def _photo_html(photo):
    if not photo:
        return ""
    pos = photo.get("pos") or "center"
    return (
        '<div class="photo"><img src="'
        + photo["path"].as_uri()
        + '" style="object-position:'
        + pos
        + '"></div>'
    )


MAST_WORD = {"inmet": "BOLETIM", "barragens": "BOLETIM", "institucional": "BOLETIM", "noticia": "MANCHETE"}
MAST_SRC = {"inmet": "INMET · AVISOS", "barragens": "ANM · BARRAGENS", "institucional": "ÓRGÃO OFICIAL", "noticia": "IMPRENSA"}


def _short_source(ev):
    kind = ev["kind"]
    if kind == "barragens":
        return "ANM"
    if kind == "inmet":
        return "INMET"
    name = ev["source"].get("name") or ""
    for cut in (",", " - ", "/"):
        name = name.split(cut)[0]
    return (name.strip().split() or ["FONTE"])[0].upper()[:14]


def _stickers(ev, page_no, label):
    """Etiquetas de colagem: pequenos adesivos com a fonte e o selo da edição."""
    short = _short_source(ev)
    if page_no == 1:
        out = [(short, 26, 296, -6, "ink"), (label, 800, 452, 6, "acc")]
        if ev["kind"] in ("inmet", "barragens"):
            out.append(("dados oficiais", 748, 236, 4, "ink"))
        return out
    return [(short, 872, 84, 5, "acc")]


def _chrome(ev, label, photo, page_no, total, body, deep=False, band=False, foot_extra=None):
    """Casca comum: foto, scrim, masthead, colagem (ruído, fita, adesivos) e pé com fonte e crédito."""
    kind = ev["kind"]
    word = MAST_WORD.get(kind, "BOLETIM")
    mast_sub = f"{label} · {MAST_SRC.get(kind, '')}" if MAST_SRC.get(kind) else label
    counter = f"{page_no}/{total}" if total > 1 else ""
    tag = f'<div class="tag">{esc(counter)}</div>' if counter else ""
    left = []
    if photo and photo.get("credit"):
        left.append(esc(photo["credit"]))
    src_line = f'Fonte: <b>{esc(ev["source"]["name"])}</b>'
    if foot_extra:
        src_line += " · " + esc(foot_extra)
    left.append(src_line)
    stickers = "".join(
        f'<div class="stick {style}" style="left:{x}px;top:{y}px;transform:rotate({rot}deg)">{esc(txt)}</div>'
        for txt, x, y, rot, style in _stickers(ev, page_no, label))
    return f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<style>{font_css()}{PAGE_CSS}
.grain{{background-image:url(data:image/png;base64,{GRAIN})}}
</style></head><body>
<div class="canvas" style="--ac:{ev['color']}">
  {_photo_html(photo)}
  <div class="scrim{deep and " deep" or ""}"></div>
  <div class="topfade"></div>
  <div class="splat"></div>
  <div class="dots"></div>
  <div class="hatch"></div>
  <div class="tape" style="left:26px;top:124px;transform:rotate(-9deg)"></div>
  <div class="top">
    <div class="brand">{wolf_svg("#efeae2", 34)}<div class="n">Observatório<br>do Vulcão</div></div>
    <div class="mrule"></div>
    <div class="mast"><b>{esc(word)}</b><span>{esc(mast_sub)}</span></div>
    {tag}
  </div>
  <div class="toprule"></div>
  {band and '<div class="band"></div>' or ''}
  <div class="ticks"><i></i><i></i><i></i><i></i></div>
  {stickers}
  {body}
  <div class="foot">
    <div>{"<br>".join(left)}</div>
    <div class="r">vulcao.org</div>
  </div>
  <div class="grain"></div>
  <div class="noise2" style="background-image:url(data:image/png;base64,{GRAIN})"></div>
</div>
{JS_CHECK}
</body></html>"""


# ------------------------------------------------------------------ números e rótulos
LEVEL_LABEL = {"Emergência Nivel 3": "EMERGÊNCIA 3", "Emergência Nivel 2": "EMERGÊNCIA 2",
               "Emergência Nivel 1": "EMERGÊNCIA 1", "Nível de Alerta": "ALERTA",
               "Sem emergência": "SEM EMERGÊNCIA"}


def _lvl(level):
    return LEVEL_LABEL.get(level or "", (level or "").upper())


def _lvl_color(level):
    if not level:
        return GREY
    if level.startswith("Emergência"):
        return RED
    if "Alerta" in level:
        return YELLOW
    return GREY


def _vol(v):
    if not v:
        return "—"
    if v >= 1_000_000:
        n = v / 1_000_000
        return (f"{n:.1f}".rstrip("0").rstrip(".").replace(".", ",") + " milhão m³") if n < 2 else \
               (f"{n:.1f}".rstrip("0").rstrip(".").replace(".", ",") + " milhões m³")
    if v >= 1000:
        return f"{v / 1000:.0f} mil m³"
    return f"{v:.0f} m³"


def _m(v):
    return (f"{v:.1f}".replace(".", ",") + " m") if v else "—"


SMALL = {"de", "da", "do", "das", "dos", "e"}


CITY_PT = {
    "AGUAI": "Aguaí", "SAO SIMAO": "São Simão", "HORTOLANDIA": "Hortolândia",
    "ANALANDIA": "Analândia", "DESCALVADO": "Descalvado", "MONTE MOR": "Monte Mor",
    "LEME": "Leme", "FORTALEZA DE MINAS": "Fortaleza de Minas",
    "POCOS DE CALDAS": "Poços de Caldas", "CALDAS": "Caldas", "ANDRADAS": "Andradas",
    "SANTA RITA DE CALDAS": "Santa Rita de Caldas", "IBITIURA DE MINAS": "Ibitiúra de Minas",
    "AGUAS DA PRATA": "Águas da Prata", "SAO JOAO DA BOA VISTA": "São João da Boa Vista",
    "SAO SEBASTIAO DO PARAISO": "São Sebastião do Paraíso", "POUSO ALEGRE": "Pouso Alegre",
    "ITATIAIUCU": "Itatiaiuçu", "OURO PRETO": "Ouro Preto", "BARAO DE COCAIS": "Barão de Cocais",
    "MOGI DAS CRUZES": "Mogi das Cruzes", "URUSSANGA": "Urussanga", "VAZANTE": "Vazante",
    "ITAPETININGA": "Itapetininga", "SAO PAULO": "São Paulo", "CONGONHAS": "Congonhas",
}


def _city_pt(name):
    """Município com acento: usa o dicionário e cai no title-case quando não conhece."""
    k = re.sub(r"\s+", " ", (name or "").strip()).upper()
    return CITY_PT.get(k) or _city(name)


def _city(name):
    parts = (name or "").strip().split()
    out = []
    for i, w in enumerate(parts):
        out.append(w.lower() if (i and w.lower() in SMALL) else w.capitalize())
    return " ".join(out)


PARTICLES = {"de", "da", "do", "das", "dos", "e"}
LEGAL_TAIL = re.compile(r"\s+(ltda|limitada|s\.?\s?a\.?|me|eireli|s/?a)\s*$", re.I)


# SIGBM entrega o nome do empreendedor sem acento; estas palavras voltam acentuadas.
OWNER_WORDS = {
    "Industrias": "Indústrias", "Mineracao": "Mineração", "Mineracoes": "Minerações",
    "Decantacao": "Decantação", "Siderurgica": "Siderúrgica", "Metalurgica": "Metalúrgica",
    "Ceramica": "Cerâmica", "Quimica": "Química", "Mecanica": "Mecânica",
    "Construcoes": "Construções", "Comercio": "Comércio", "Distribuicao": "Distribuição",
    "Fundicao": "Fundição", "Extracao": "Extração", "Navegacao": "Navegação",
    "Participacoes": "Participações", "Servicos": "Serviços", "Tecnica": "Técnica",
    "Agropecuaria": "Agropecuária", "Agua": "Água", "Minerios": "Minérios",
    "Minerais": "Minerais", "Calcario": "Calcário", "Fertilizantes": "Fertilizantes",
}


def _owner(owner):
    """Nome do empreendedor como está no SIGBM, só arrumado: sem cortar a empresa."""
    o = re.sub(r"\s+", " ", (owner or "").strip())
    if not o:
        return ""
    out = []
    for tok in re.split(r"(\s+|[-/])", o):
        if not tok.strip() or tok in "-/":
            out.append(tok)
            continue
        low = tok.lower()
        if low in PARTICLES:
            out.append(low)
        elif len(tok) <= 3 and tok.isupper():
            out.append(tok)                      # siglas: INB, S.A, CGH
        elif tok.isupper() or tok.islower():
            out.append(tok.capitalize())
        else:
            out.append(tok)
    name = "".join(out).strip(" ,-")
    return " ".join(OWNER_WORDS.get(w, w) for w in name.split(" "))


def _registry():
    reg = load("dam-registry.json")
    if reg:
        return reg
    # Sem o CSV do SIGBM ainda: cai para o boletim, que só tem nome, nível e cidade.
    board = load("dam-board.json")
    dams = [{"name": x.get("name"), "level": {"Emergência 1": "Emergência Nivel 1", "Alerta": "Nível de Alerta"}.get(x.get("level"), x.get("level")),
             "municipality": x.get("city"), "uf": x.get("uf")} for x in (board.get("region_dams") or [])]
    return {"counts": {"registered": board.get("registered"), "alert_or_emergency": board.get("national_alert_or_emergency")},
            "region": {"dams": dams}, "radius": {"dams": [], "total": 0, "km": 150, "by_level": {}}}


GLOSS = {"CRI": "categoria de risco", "DPA": "dano potencial associado",
         "DCE": "declaração de condição de estabilidade", "PNSB": "Política Nacional de Segurança de Barragens",
         "PAEBM": "plano de ação emergencial"}


def _nverb(n, one, many):
    """Número + verbo com concordância: 1 agravou, 2 agravaram."""
    return f"{n} {one if n == 1 else many}"


def _chipband(items, kicker=""):
    """Faixa de adesivos com dado curto: preenche o pé da página em colagem."""
    items = [t for t in items if t]
    if not items:
        return ""
    rots = (-2.4, 1.7, -1.3, 2.2, -1.9, 1.2)
    chips = "".join(
        f'<span class="chb" style="transform:rotate({rots[i % len(rots)]}deg)">{t}</span>'
        for i, t in enumerate(items))
    k = f'<div class="chk">{esc(kicker)}</div>' if kicker else ""
    return f'<div class="chband">{k}<div class="chrow">{chips}</div></div>'


def _gloss(sigla, glossed):
    """Explica a sigla na primeira vez que ela aparece na página."""
    if sigla in glossed:
        return ""
    glossed.add(sigla)
    return f' <span class="gl">({GLOSS[sigla]})</span>'


def _dam_facts(x, glossed=None):
    """O que o SIGBM diz de cada barragem, em duas linhas curtas."""
    glossed = glossed if glossed is not None else set()
    a = [esc(_owner(x.get("owner"))), esc(f"{x.get('municipality')}/{x.get('uf')}")]
    if x.get("structure"):
        a.append(esc(x["structure"].lower()))
    if x.get("status"):
        a.append(esc(x["status"].lower()))
    b = [_vol(x.get("volume_m3")), _m(x.get("height_m")) + " de altura"]
    if x.get("cri"):
        b.append("CRI " + esc(x["cri"].lower()) + _gloss("CRI", glossed))
    if x.get("dpa"):
        b.append("DPA " + esc(x["dpa"].lower()) + _gloss("DPA", glossed))
    sep = '<span class="sep">·</span>'
    return sep.join(a), sep.join(b)


# ------------------------------------------------------- mudanças do registro
# O coletor (scripts/collect-dam-registry.mjs) guarda o retrato do SIGBM em
# public/data/dam-snapshot.json e grava public/data/dam-changes.json com o que mudou
# desde a leitura anterior. Aqui só leio esse diff e monto o post.


_NUM = {1: "UMA", 2: "DUAS", 3: "TRÊS", 4: "QUATRO", 5: "CINCO", 6: "SEIS", 7: "SETE", 8: "OITO", 9: "NOVE", 10: "DEZ"}


def _num(n):
    return _NUM.get(n, str(n))


def detect_dam_changes(reg, out_dir=None):
    """Um evento por conjunto de mudanças: enquanto nada muda no registro, não sai post de novo."""
    ch = load("dam-changes.json") or {}
    changes = ch.get("changes") or []
    if not changes:
        return []
    ups = [c for c in changes if c["dir"] == "up"]
    downs = [c for c in changes if c["dir"] == "down" and c["kind"] != "gone"]
    gone = [c for c in changes if c["kind"] == "gone"]
    key = "dam-chg-" + hashlib.sha1(json.dumps(
        sorted(f"{c['id']}:{c['kind']}:{c['before']}->{c['after']}" for c in changes)).encode()).hexdigest()[:12]
    if len(changes) == 1 and changes[0]["kind"] == "level":
        headline = f"{_short_dam(changes[0]['name']).upper()} MUDOU DE NÍVEL"
    elif len(changes) == 1:
        headline = f"{_short_dam(changes[0]['name']).upper()} MUDOU DE {changes[0]['kind'].upper()}"
    elif ups and downs:
        headline = f"{_num(len(changes))} BARRAGENS MUDARAM DE NÍVEL"
    elif ups:
        headline = f"{_num(len(changes))} BARRAGENS ENTRARAM NO ALERTA"
    else:
        headline = f"{_num(len(changes))} BARRAGENS SAÍRAM DO ALERTA"
    counts = reg.get("counts") or {}
    def _verb(n, one, many):
        return one if len(n) == 1 else many

    parts = []
    if downs:
        parts.append(f"{_num(len(downs)).capitalize()} {_verb(downs, 'aliviou', 'aliviaram')}")
    if ups:
        parts.append(f"{_num(len(ups)).lower()} {_verb(ups, 'agravou', 'agravaram')}")
    lead = " e ".join(parts) + " desde a leitura anterior. " if parts else "Nenhuma mudança de nível desde a leitura anterior. "
    lead += f"O país segue com {counts.get('alert_or_emergency') or '—'} barragens em alerta ou emergência."
    if gone:
        lead += f" {_num(len(gone)).capitalize()} {_verb(gone, 'saiu', 'saíram')} do cadastro."
    return [{
        "kind": "barragens-mudanca",
        "key": key,
        "priority": 11,
        "kicker": "MUDOU",
        "color": RED,
        "headline": headline,
        "lead": lead,
        "numbers": [(str(len(changes)), "mudanças no registro"),
                    (str(len(ups)), "agravou" if len(ups) == 1 else "agravaram"),
                    (str(len(downs)), "aliviou" if len(downs) == 1 else "aliviaram"),
                    (str(counts.get("alert_or_emergency") or ""), "no país em alerta")],
        "facts": [("Registro", f"SIGBM/ANM de {_br((reg.get('source') or {}).get('updated_at') or '')}"),
                  ("Comparado com", _br(ch.get("from") or "—"))],
        "source": {"name": "ANM, SIGBM — barragens de mineração", "url": (reg.get("source") or {}).get("url") or "",
                   "display": "SIGBM/ANM, dados abertos"},
        "side": "barragens · vulcao.org",
        "link": SITE,
        "published_at": reg.get("generated_at"),
        "data": {"changes": changes, "as_of": (reg.get("source") or {}).get("updated_at"),
                 "from": ch.get("from"), "to": ch.get("to")},
    }]


def page_chg_cover(ev, label, photo, total, no=1, scale=1.0):
    """Capa da mudança: o que aconteceu, quantas agravaram e quantas aliviaram."""
    ch = (ev.get("data") or {}).get("changes") or []
    ups = [c for c in ch if c["dir"] == "up"]
    downs = [c for c in ch if c["dir"] == "down"]
    size, _ = head_size(ev["headline"], width=900, max_h=300)
    size = int(size * scale)
    rail = "".join(f'<div class="cell{" wide" if i == 0 else ""}"><span class="k">{esc(k)}</span><span class="v">{esc(v)}</span></div>'
                   for i, (k, v) in enumerate(ev.get("numbers") or []))
    chips = [f"{_short_dam(c['name'])} · {_lvl(c['after']) if c.get('after') else 'saiu do cadastro'}" for c in ups[:4]]
    chips_html = ('<div class="chips">' + "".join(f'<span class="chip">{esc(c)}</span>' for c in chips) + "</div>") if chips else ""
    body = f"""<div class="body">
    <div class="kick"><span class="pill">{esc(ev["kicker"])}</span><span class="where">{esc(label)} · ANM · SIGBM</span></div>
    <div class="head" style="font-size:{size}px">{_head_html(ev["headline"])}</div>
    <div class="deck">{esc(ev.get("lead") or "")}</div>
    <div class="rail">{rail}</div>
    {chips_html}
  </div>"""
    return _chrome(ev, label, photo, no, total, body, band=True, foot_extra=_foot_stamp(ev))


def page_chg_list(ev, label, photo, total, no=2):
    """Página 2: a lista do que mudou, de um nível para o outro."""
    ch = (ev.get("data") or {}).get("changes") or []
    order = {"level": 0, "cri": 1, "dpa": 2, "new": 3, "gone": 4}
    rows = []
    for c in sorted(ch, key=lambda c: (order.get(c["kind"], 9), 0 if c["dir"] == "up" else 1)):
        sub = " · ".join([v for v in [_owner(c.get("owner")), f"{_city(c.get('municipality'))}/{c.get('uf')}"] if v])
        before = _lvl(c["before"]) if c["kind"] == "level" and c.get("before") else (c.get("before") or "novo cadastro")
        after = _lvl(c["after"]) if c["kind"] == "level" and c.get("after") else (c.get("after") or "saiu")
        if c["kind"] in ("cri", "dpa"):
            before = f"{c['kind'].upper()} {c['before'] or '—'}"
            after = f"{c['kind'].upper()} {c['after'] or '—'}"
        rows.append(f"""<div class="chg"><div><div class="nm">{esc(_full_dam(c.get('name') or ''))}</div>
      <div class="sub">{esc(sub)}</div></div>
      <div class="to"><span class="from">{esc(before)}</span><span class="arw">→</span>
      <span class="now dir-{c['dir']}">{esc(after)}</span></div></div>""")
    body = f"""<div class="dbody">
    <div class="dkick">o que mudou desde a última leitura</div>
    <div class="dtitle">DE UM NÍVEL<br><span class="acc">PARA OUTRO</span></div>
    <div class="rows tight spread">{''.join(rows)}</div>
    <div class="dmid" style="margin-top:20px;font-size:20px">Agravar é entrar em nível de emergência: mais monitoramento, plano de ação e aviso a quem está a jusante. Aliviar é sair, mas a barragem segue no cadastro com o risco registrado.</div>
    {_chipband([_nverb(sum(1 for c in ch if c['dir'] == 'up'), "agravou", "agravaram"),
                _nverb(sum(1 for c in ch if c['dir'] == 'down'), "aliviou", "aliviaram"),
                f"{len(ch)} mudanças no total"], "o balanço")}
    <div class="dnote">Comparação entre o SIGBM de <b>{esc(_br((ev.get('data') or {}).get('to') or (ev.get('data') or {}).get('as_of') or ''))}</b> e a leitura de <b>{esc(_br((ev.get('data') or {}).get('from') or '—'))}</b>.</div>
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def page_chg_region(ev, label, photo, total, no=3):
    """Página 3: a região e o raio de 150 km, com empresa, município e quem mudou marcado."""
    reg = _registry()
    radius = reg.get("radius") or {}
    dams = radius.get("dams") or []
    region = reg.get("region") or {}
    n_region = region.get("total") or len(region.get("dams") or [])
    n_mining_region = sum(1 for d in (region.get("dams") or []) if (d.get("type") or "").startswith("minera"))
    n_other = max(0, n_region - n_mining_region)
    changed = {c["id"] for c in (ev.get("data") or {}).get("changes") or []}

    def rows_for(part, start):
        out = []
        for i, x in enumerate(part, start):
            mark = ('<span class="now dir-up" style="font-size:8.5px;padding:3px 5px 2px;'
                    'border-radius:0;margin-left:6px">MUDOU</span>') if x.get("id") in changed else ""
            out.append(f"""<div class="row"><span class="rk">{i:02d}</span>
      <span class="nm" style="font-size:14.5px">{esc(_full_dam(x.get('name') or ''))}{mark}
        <span class="sub2">{esc(_owner(x.get('owner')))} · {esc(_city_pt(x.get('municipality')))}/{esc(x.get('uf'))}</span></span>
      <span class="mt" style="font-size:9.5px"><span class="dot" style="background:{_lvl_color(x.get('level'))}"></span>{esc(_lvl(x.get('level')))}</span></div>""")
        return "".join(out)

    half = (len(dams) + 1) // 2
    st, cities = {}, {}
    for x in dams:
        st[x.get("uf") or "—"] = st.get(x.get("uf") or "—", 0) + 1
        c = _city_pt(x.get("municipality"))
        cities[c] = cities.get(c, 0) + 1
    ufband = " · ".join(f"{uf} {n}" for uf, n in sorted(st.items(), key=lambda kv: -kv[1]))
    city_line = " · ".join(f"{c} {n}" for c, n in sorted(cities.items(), key=lambda kv: (-kv[1], kv[0])))
    band = [f"{len(dams)} de mineração", ufband,
            _nverb(len(changed & {x.get('id') for x in dams}), "mudou no raio", "mudaram no raio")]
    body = f"""<div class="dbody">
    <div class="dkick">região · raio de {radius.get('km') or 150} km · {len(dams)} barragens de mineração</div>
    <div class="dtitle">O RAIO<br><span class="acc">DE 150 KM</span></div>
    <div class="dcols" style="align-items:flex-start">
      <div class="dcolL"><div class="rows tight">{rows_for(dams[:half], 1)}</div></div>
      <div class="dcolL"><div class="rows tight">{rows_for(dams[half:], half + 1)}</div></div>
    </div>
    <div class="dmid" style="margin-top:16px;font-size:18px">Onde estão as {len(dams)}: {esc(city_line)}.</div>
    {_chipband(band, "onde estão")}
    <div class="dnote">Só entram aqui as barragens de mineração do SIGBM. As outras <b>{n_other}</b> da região — 9 áreas de resíduos de bauxita da Alcoa (ARB 1 a 8 e 6A), Cipó, Bortolan, Saturnino de Brito e Campo do Meio — não são de mineração, ficam em Caldas e Poços de Caldas e estão no mapa do site. <b>MUDOU</b> marca quem mudou de nível desde a leitura anterior.</div>
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def page_chg_national(ev, label, photo, total, no=4):
    """Página 4: o país, para situar a mudança no total."""
    reg = _registry()
    counts = reg.get("counts") or {}
    by = counts.get("by_level") or {}
    cells = [("EMERGÊNCIA 3", by.get("Emergência Nivel 3", 0), RED), ("EMERGÊNCIA 2", by.get("Emergência Nivel 2", 0), RED),
             ("EMERGÊNCIA 1", by.get("Emergência Nivel 1", 0), RED), ("ALERTA", by.get("Nível de Alerta", 0), YELLOW)]
    brk = "".join(f'<div class="c"><span class="v" style="color:{c}">{v}</span><span class="k">{k}</span></div>' for k, v, c in cells)
    ca = (reg.get("country_alert") or {}).get("dams") or []
    st = {}
    for x in ca:
        st[x.get("uf") or "—"] = st.get(x.get("uf") or "—", 0) + 1
    top = sorted(st.items(), key=lambda kv: -kv[1])[:5]
    st_rows = "".join(f'<div class="sl"><span>{esc(uf)}</span><b>{n}</b></div>' for uf, n in top)
    urgent_rows = []
    for i, u in enumerate((reg.get("country_urgent") or [])[:4], 1):
        urgent_rows.append(f"""<div class="row"><span class="rk">{i:02d}</span>
      <span class="nm" style="font-size:20px">{esc(_short_dam(u.get('name')))}<span class="sub2">{esc(_owner(u.get('owner')))} · {esc(_city(u.get('municipality')))}/{esc(u.get('uf'))}</span></span>
      <span class="mt" style="font-size:10.5px"><span class="dot" style="background:{_lvl_color(u.get('level'))}"></span>{esc(_lvl(u.get('level')))}</span></div>""")
    card = (f'<div class="sgc natcard"><div class="sn" style="margin-top:0">onde estão as {counts.get("alert_or_emergency") or ""}</div>'
            f'{st_rows}<div class="sl" style="border-bottom:0"><span>estados</span><b>{len(st)}</b></div></div>') if st_rows else ""
    body = f"""<div class="dbody" style="top:220px">
    <div class="dkick">no brasil · mineração</div>
    <div class="natrow"><div>
      <div class="bignum">{esc(str(counts.get("alert_or_emergency") or ""))}</div>
      <div class="biglab">barragens em alerta<br>ou emergência no país</div>
    </div>{card}</div>
    <div class="bigbreak">{brk}</div>
    <div class="bigsrc">números do SIGBM em {esc(_br((reg.get('source') or {}).get('updated_at') or ''))} · outras {by.get("Sem emergência", 0)} cadastradas estão sem emergência</div>
    <div class="rows tight spread" style="margin-top:24px">{"".join(urgent_rows)}</div>
    <div class="dnote">No boletim de novembro a ANM registrava <b>60</b> em emergência 1 e <b>9</b> em alerta; hoje são {by.get("Emergência Nivel 1", 0)} e {by.get("Nível de Alerta", 0)}. O total de barragens em alerta ou emergência segue em {counts.get("alert_or_emergency") or "—"}.</div>
    {_chipband([f"{counts.get('registered') or ''} cadastradas", f"{len(st)} estados", "boletim da ANM de nov/2026"], "o país em números")}
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def page_chg_learn(ev, label, photo, total, no=5):
    """Página 5: didática — o que quer dizer cada nível (Res. ANM 95/2022, arts. 41 e 42), CRI e DPA."""
    reg = _registry()
    body = f"""<div class="dbody">
    <div class="dkick">como ler a mudança</div>
    <div class="dtitle">O QUE É MUDAR<br>DE <span class="acc">NÍVEL</span></div>
    <div class="dmid">O nível é declarado pelo empreendedor e reconhecido pela ANM. Quanto mais alto, mais perto do rompimento e mais obrigação de avisar e tirar quem está na zona de autossalvamento, logo abaixo da barragem.</div>
    <div class="scale">
      <div class="s s1"><div class="n">1</div><div class="t">emergência 1 · risco alto</div></div>
      <div class="s s2"><div class="n">2</div><div class="t">emergência 2 · anomalia não controlada</div></div>
      <div class="s s3"><div class="n">3</div><div class="t">emergência 3 · ruptura inevitável</div></div>
    </div>
    <div class="dcols" style="margin-top:24px">
      <div class="dcolL">
        <div class="rows tight spread">
          <div class="row"><span class="rk">1</span><span class="nm" style="font-size:15px">emergência declarada<span class="sub2">o plano de emergência (PAEBM) é executado, a ANM é avisada e o lançamento de rejeito é interrompido</span></span></div>
          <div class="row"><span class="rk">2</span><span class="nm" style="font-size:15px">evacuação preventiva<span class="sub2">a Defesa Civil organiza a saída de quem está na zona de autossalvamento</span></span></div>
          <div class="row"><span class="rk">3</span><span class="nm" style="font-size:15px">evacuação imediata<span class="sub2">sirene e saída imediata da zona de autossalvamento, com Defesa Civil e ANM</span></span></div>
        </div>
        <div class="dmid" style="margin-top:20px">Sair do nível é alívio, mas não é alta: a barragem continua no cadastro, com risco e dano registrados.</div>
        <div class="dmid" style="margin-top:14px;font-size:17px;color:#9a938a">Quando o nível muda no SIGBM, a mudança aparece aqui e na página de cada barragem no mesmo dia da coleta.</div>
      </div>
      <div class="dcolR">
        <div class="sgc"><div class="sg">CRI</div><div class="sn">categoria de risco</div>
          <div class="sp">o risco de a barragem romper</div><div class="ss"><i>alta</i><i>média</i><i>baixa</i></div></div>
        <div class="sgc alt"><div class="sg">DPA</div><div class="sn">dano potencial associado</div>
          <div class="sp">o estrago rio abaixo se ela romper</div><div class="ss"><i>alto</i><i>médio</i><i>baixo</i></div></div>
      </div>
    </div>
    {_chipband(["alerta é anomalia sob controle", "quem declara é o empreendedor", "a ANM reconhece e acompanha", "sair do nível não é alta"], "em uma linha")}
    <div class="dnote">Níveis, plano de emergência e evacuação: <b>Resolução ANM nº 95/2022, arts. 41 e 42</b>. Dados do <b>SIGBM</b> de {esc(_br((reg.get('source') or {}).get('updated_at') or ''))}.</div>
  </div>"""
    return _chrome(ev, label, photo, total, no, body, deep=True, foot_extra=_foot_stamp(ev))


# ------------------------------------------------------------------------ páginas
def page_cover(ev, label, photo, total=1, scale=1.0):
    """Capa: foto cheia, masthead, etiqueta, título grande a ~3/4, dados e cidades em chips."""
    d = ev.get("data") or {}
    kind = ev["kind"]
    size, _ = head_size(ev["headline"], width=900, max_h=300)
    size = int(size * scale)
    deck, rail, chips, where = "", [], [], ""

    if kind == "inmet":
        cities = d.get("cities") or []
        risk = (d.get("risks") or [""])[0].strip().rstrip(".")
        window = d.get("window") or ""
        instr = " ".join(d.get("instructions") or [])
        phone = re.search(r"\b(199|193|190)\b", instr)
        anomaly = ""
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*º?C\s*acima", risk)
        anom_label = "ANOMALIA"
        if m:
            anomaly = "+" + m.group(1).replace(",", ".") + " ºC ACIMA DA MÉDIA"
        else:
            h = re.search(r"entre\s*(\d+)\s*%\s*e\s*(\d+)\s*%", risk)
            anom_label = "UMIDADE RELATIVA"
            if h:
                anomaly = f"{h.group(2)}–{h.group(1)}%"
        if risk:
            deck = f'<div class="deck">{esc(risk)}.</div>'
        n_muni = d.get("municipalities_total")
        rail = [("VIGÊNCIA", window or "—"), (anom_label, anomaly or "—"),
                ("NOSSO RECORTE", str(len(cities)))]
        if n_muni:
            rail.append(("MUNICÍPIOS NO AVISO", f"{n_muni:,}".replace(",", ".")))
        if phone:
            rail.append(("DEFESA CIVIL", phone.group(1)))
        chips = [str(c) for c in cities]
        where = f"INMET · AVISO {d.get('alert_id') or ''} · {label}".replace("  ", " ")

    elif kind == "barragens":
        reg = _registry()
        dams = (reg.get("region") or {}).get("dams") or []
        emerg = [x for x in dams if (x.get("level") or "").startswith("Emergência")]
        alerta = [x for x in dams if (x.get("level") or "") == "Nível de Alerta"]
        counts = reg.get("counts") or {}
        # a capa fala de Caldas: só entram as barragens dessa cidade (as da INB), não a região toda
        city = (label or "").split("/")[0].strip().upper()
        here = [x for x in dams if (x.get("municipality") or "").strip().upper().startswith(city)] or dams
        emerg = [x for x in here if (x.get("level") or "").startswith("Emergência")]
        alerta = [x for x in here if (x.get("level") or "") == "Nível de Alerta"]
        deck_txt = f"{len(emerg)} em emergência 1 e {len(alerta)} em alerta na mesma cidade."
        deck = f'<div class="deck">{esc(deck_txt)}</div>'
        rail = [("EM EMERGÊNCIA 1", str(len(emerg))), ("EM ALERTA", str(len(alerta))),
                ("NO PAÍS EM ALERTA", str(counts.get("alert_or_emergency") or ""))]
        chips = [f"{_short_dam(x.get('name'))} · {_lvl(x.get('level'))}" for x in here if x.get("level")]
        where = f"{label} · ANM · SIGBM"

    else:
        off = d.get("official") or ev["source"].get("official")
        via = d.get("via") or (ev.get("via") or {}).get("name") or ""
        dt = parse_dt(ev.get("published_at"))
        if off:
            deck = f'<div class="deck">Informação oficial do {esc(off["full"])}.</div>'
            rail = [("ÓRGÃO", off["name"]), ("VEÍCULO", via or "—"), ("DATA", dt.strftime("%d/%m/%Y") if dt else "—")]
            where = f"{label} · {off['name']} · INFORMAÇÃO OFICIAL"
        else:
            deck = f'<div class="deck">Publicado por {esc(ev["source"]["name"])}.</div>'
            rail = [("VEÍCULO", ev["source"]["name"]), ("DATA", dt.strftime("%d/%m/%Y") if dt else "—")]
            where = f"{label} · {ev['source']['name']}"

    rail_html = ""
    if rail:
        rail_html = '<div class="rail">' + "".join(
            f'<div class="cell{" wide" if i == 0 else ""}"><span class="k">{esc(k)}</span><span class="v">{esc(v)}</span></div>'
            for i, (k, v) in enumerate(rail)) + "</div>"
    chips_html = ""
    if chips:
        chips_html = '<div class="chips">' + "".join(f'<span class="chip">{esc(c)}</span>' for c in chips) + "</div>"
    body = f"""<div class="body">
    <div class="kick"><span class="pill">{esc(ev["kicker"])}</span><span class="where">{esc(where)}</span></div>
    <div class="head" style="font-size:{size}px">{_head_html(ev["headline"])}</div>
    {deck}
    {rail_html}
    {chips_html}
  </div>"""
    return _chrome(ev, label, photo, 1, total, body, band=(kind in ("inmet", "barragens")),
                   foot_extra=_foot_stamp(ev))


def _short_dam(name):
    n = (name or "").replace("Bacia Nestor Figueiredo - BNF", "BNF").replace("Barragem de Rejeitos - BAR", "BAR")
    n = re.sub(r"^BARRAGEM\s+", "", n, flags=re.I)
    return n


def _foot_stamp(ev):
    """Selo de fonte com data, somado ao nome do órgão no pé da peça."""
    d = ev.get("data") or {}
    kind = ev["kind"]
    if kind == "inmet":
        return f"aviso {d.get('alert_id') or ''} · emitido {d.get('window', '').split(' → ')[0] or ''}"
    if kind == "barragens":
        reg = _registry()
        upd = (reg.get("source") or {}).get("updated_at") or ""
        return f"SIGBM atualizado em {_br(upd) if upd else _br((load('dam-board.json') or {}).get('data_until'))}"
    dt = parse_dt(ev.get("published_at"))
    via = (ev.get("via") or {}).get("name") or ""
    bits = []
    if ev["source"].get("official"):
        bits.append("informação oficial" + (f" de {dt:%d/%m/%Y}" if dt else ""))
        if via:
            bits.append("via " + via)
    elif dt:
        bits.append(dt.strftime("%d/%m/%Y"))
    return " · ".join(bits)


def _br(iso):
    d = parse_dt(iso)
    return d.strftime("%d/%m/%Y") if d else (iso or "")


def _full_dam(name):
    n = (name or "").strip()
    n = n.replace("Bacia Nestor Figueiredo - BNF", "Bacia Nestor Figueiredo (BNF)")
    n = n.replace("Barragem de Rejeitos - BAR", "Barragem de Rejeitos (BAR)")
    return re.sub(r"^BARRAGEM\s+", "Barragem ", n, flags=re.I)


def _legal(x):
    bits = []
    if x.get("dce_at"):
        bits.append("DCE em " + str(x["dce_at"])[:10])
    if x.get("pnsb"):
        bits.append("na PNSB")
    if x.get("paebm"):
        bits.append("com PAEBM")
    return " · ".join(bits)


def page_dams_detail(ev, label, photo, total, no=2):
    """Página 2: cada barragem da cidade por dentro, com o que o SIGBM registra."""
    reg = _registry()
    dams = [x for x in (reg.get("region") or {}).get("dams") or []
            if (x.get("registry") or "").startswith("SIGBM")]
    blocks = []
    glossed = {"CRI", "DPA"}   # explicados nos cartões de colagem, ao lado
    for x in dams:
        a, b = _dam_facts(x, glossed)
        legal = _legal(x)
        blocks.append(f"""<div class="dam"><div class="hd"><span class="lv" style="background:{_lvl_color(x.get('level'))}">{esc(_lvl(x.get('level')))}</span>
      <span class="nm">{esc(_full_dam(x.get('name')))}</span></div>
      <div class="fx">{a}<br>{b}{("<br>" + esc(legal)) if legal else ""}</div></div>""")
    pnsb = sum(1 for x in dams if x.get("pnsb"))
    paebm = sum(1 for x in dams if x.get("paebm"))
    dce = next((x.get("dce_at") for x in dams if x.get("dce_at")), "")
    band = [f"{len(dams)} barragens da INB em Caldas",
            f"{pnsb} na PNSB", f"{paebm} com PAEBM",
            (f"DCE entregue em {esc(_br(dce[:10]))}" if dce else ""),
            "INB · Indústrias Nucleares do Brasil"]
    owners = {_owner(x.get("owner")) for x in dams if x.get("owner")}
    sed = [x for x in dams if (x.get("structure") or "").lower().startswith("sediment")]
    rej = [x for x in dams if (x.get("structure") or "").lower().startswith("rejeito")]
    mid = []
    if len(owners) == 1:
        one = owners.pop()
        # "Industrias Nucleares do Brasil S.A - INB" vira "a INB (Indústrias Nucleares do Brasil S.A)",
        # senão a frase sai com dois artigos e concordância errada.
        m = re.match(r"^(.*?)\s+-\s+([A-Z0-9.]{2,10})$", one)
        if m:
            mid.append(f"Todas são da {m.group(2)} ({m.group(1)}):")
        else:
            mid.append("Todas são da empresa " + one + ":")
    parts = []
    if sed:
        parts.append(f"{len(sed)} guarda{'m' if len(sed) > 1 else ''} sedimentos")
    if rej:
        ore = next((x.get("ore") for x in rej if x.get("ore")), "")
        parts.append(f"{len(rej)} guarda{'m' if len(rej) > 1 else ''} rejeitos" + (f" de {ore.lower()}" if ore else ""))
    if parts:
        mid.append(" e ".join(parts) + ".")
    cards = f"""<div class="dcolR">
      <div class="sgc"><div class="sg">CRI</div>
        <div class="sn">categoria de risco</div>
        <div class="sp">o risco de a barragem romper</div>
        <div class="ss"><i>alta</i><i>média</i><i>baixa</i></div></div>
      <div class="sgc alt"><div class="sg">DPA</div>
        <div class="sn">dano potencial associado</div>
        <div class="sp">o estrago rio abaixo se ela romper</div>
        <div class="ss"><i>alto</i><i>médio</i><i>baixo</i></div></div>
    </div>"""
    body = f"""<div class="dbody">
    <div class="dkick">cada uma, por dentro · {len(dams)} barragens</div>
    <div class="dtitle">O QUE O REGISTRO<br>DA ANM <span class="acc">DIZ</span></div>
    <div class="dmid">{esc(" ".join(mid))}</div>
    <div class="dcols"><div class="dcolL"><div class="dams">{"".join(blocks)}</div></div>{cards}</div>
    {_chipband(band, "o que o registro soma")}
    <div class="dnote">Volume, altura, CRI e DPA são os campos do <b>SIGBM</b> · dados de <b>{esc(_br((reg.get('source') or {}).get('updated_at') or ''))}</b></div>
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def _pct(v):
    try:
        return f"{float(v):.1f}".replace(".", ",") + "%"
    except (TypeError, ValueError):
        return "—"


def page_dams_alcoa(ev, label, photo, total, no=3):
    """Página 3: as barragens de resíduo industrial da Alcoa e os reservatórios da DME."""
    reg = _registry()
    dams = [x for x in (reg.get("region") or {}).get("dams") or []
            if (x.get("type") or "") == "resíduo industrial" and (x.get("short") or "").startswith("ARB")]
    glossed = set()
    rows = []
    for x in dams:
        sub = " · ".join([v for v in [esc((x.get("status") or "").lower()),
                                      (_m(x.get("height_m")) + " de altura") if x.get("height_m") else "",
                                      ("DPA " + esc((x.get("dpa") or "").lower()) + _gloss("DPA", glossed)) if x.get("dpa") else "",
                                      ("não atestada" if x.get("stability") == "não atestada" else "")] if v])
        right = ""
        if x.get("mpmg_forecast") or x.get("mpmg_progress") is not None:
            bits = []
            if x.get("mpmg_forecast"):
                bits.append("até " + esc(x["mpmg_forecast"]))
            if x.get("mpmg_progress") is not None:
                bits.append(esc(str(x["mpmg_progress"])) + "%")
            right = '<span class="mt">descaracterização<br>' + " · ".join(bits) + "</span>"
        rows.append(f"""<div class="row"><span class="nm">{esc(x.get('short'))}<span class="sub2">{sub}</span></span>{right}</div>""")
    res = (reg.get("reservoirs") or {})
    dme = ""
    if res.get("reservoirs"):
        cells = "".join(
            f'<div class="r"><span class="n">{esc(r.get("name"))}</span>'
            f'<span class="v"><b>{_pct(r.get("volume_pct"))}</b> do volume útil</span>'
            f'<span class="n">{esc(r.get("level") or "")}</span></div>'
            for r in res["reservoirs"])
        dme = f'<div class="dnote" style="margin-top:22px">reservatórios da DME · medição de {esc(res.get("as_of") or "")}</div><div class="dmerow">{cells}</div>'
    body = f"""<div class="dbody">
    <div class="dkick">resíduo industrial · zona sul</div>
    <div class="dtitle">AS <span class="acc">{len(dams)}</span> DA<br>ALCOA</div>
    <div class="dmid" style="font-size:21px">Cinco com estabilidade não atestada e operação suspensa; quatro erguidas a montante.</div>
    <div class="rows tight">{''.join(rows)}</div>
    {dme}
    <div class="dnote">Fonte: FEAM/SEMAD-MG, SNISB/ANA e MPMG · fora do recorte, as represas de pequeno porte do cadastro nacional.</div>
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def page_dams_top(ev, label, photo, total, top=10, no=4):
    """Página 3: as dez barragens mais críticas no raio de 150 km."""
    reg = _registry()
    radius = reg.get("radius") or {}
    dams = (radius.get("dams") or [])[:top]
    rows = []
    for i, x in enumerate(dams, 1):
        hi = " hi" if _lvl_color(x.get("level")) != GREY else ""
        own = _owner(x.get("owner"))
        sub = " · ".join([v for v in [own, f"{_city_pt(x.get('municipality'))}/{x.get('uf')}"] if v])
        rows.append(f"""<div class="row{hi}"><span class="rk">{i:02d}</span>
      <span class="nm">{esc(_short_dam(x.get('name')))}<span class="sub2">{esc(sub)}</span></span>
      <span class="mt"><span class="dot" style="background:{_lvl_color(x.get('level'))}"></span>{esc(_lvl(x.get('level')))}</span></div>""")
    km = radius.get("km") or 150
    total_radius = radius.get("total") or len(dams)
    st = {}
    for x in dams:
        st[x.get("uf") or "—"] = st.get(x.get("uf") or "—", 0) + 1
    band = [f"{uf} {n}" for uf, n in sorted(st.items(), key=lambda kv: -kv[1])]
    band.append(f"{sum(1 for x in dams if (x.get('level') or '').startswith('Emergência'))} em emergência")
    e1 = [x for x in (radius.get("dams") or []) if (x.get("level") or "").startswith("Emergência")]
    mid = ""
    if e1:
        cnt = {}
        for x in e1:
            m = _city_pt(x.get("municipality"))
            if m:
                cnt[m] = cnt.get(m, 0) + 1
        NUMW = {1: "uma", 2: "duas", 3: "três", 4: "quatro", 5: "cinco", 6: "seis"}
        pieces = [f"{NUMW.get(n, str(n))} em {m}" for m, n in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))]
        if pieces:
            mid = f"{len(e1)} em emergência 1 no raio: " + (
                ", ".join(pieces[:-1]) + " e " + pieces[-1] if len(pieces) > 1 else pieces[0]) + "."
    body = f"""<div class="dbody">
    <div class="dkick">num raio de {km} km · {total_radius} barragens</div>
    <div class="dtitle">AS <span class="acc">{len(dams)}</span> MAIS<br>CRÍTICAS</div>
    <div class="dmid">{esc(mid)}</div>
    <div class="rows tight spread">{"".join(rows)}</div>
    {_chipband(band, "onde estão as dez")}
    <div class="dnote">Empreendedor de cada uma · ordem: nível de emergência, depois risco, dano e volume</div>
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def page_dams_others(ev, label, photo, total, top=10, no=5):
    """Página 4: as demais barragens do raio, com o nível de cada uma."""
    reg = _registry()
    radius = reg.get("radius") or {}
    dams = (radius.get("dams") or [])[top:]
    rows = []
    glossed = {"CRI", "DPA"}   # já explicados na página 2
    for i, x in enumerate(dams, top + 1):
        sub = " · ".join([v for v in [_owner(x.get("owner")), (x.get("structure") or "").lower(),
                                      _vol(x.get("volume_m3")),
                                      ("CRI " + x["cri"].lower()) if x.get("cri") else ""] if v])
        gl = _gloss("CRI", glossed) if x.get("cri") else ""
        rows.append(f"""<div class="row"><span class="rk">{i:02d}</span>
      <span class="nm">{esc(_full_dam(x.get('name')))}<span class="sub2">{esc(sub)}{gl}</span></span>
      <span class="mt"><span class="dot" style="background:{_lvl_color(x.get('level'))}"></span>{esc(_city_pt(x.get('municipality')))}/{esc(x.get('uf'))} · {esc(_lvl(x.get('level')))}</span></div>""")
    st = {}
    for x in dams:
        st[x.get("uf") or "—"] = st.get(x.get("uf") or "—", 0) + 1
    band = [f"{uf} {n}" for uf, n in sorted(st.items(), key=lambda kv: -kv[1])]
    lv_count = {}
    for x in dams:
        lv_count[_lvl(x.get("level")).lower()] = lv_count.get(_lvl(x.get("level")).lower(), 0) + 1
    band += [f"{n} {lv}" for lv, n in sorted(lv_count.items(), key=lambda kv: -kv[1])]
    by = radius.get("by_level") or {}
    parts = []
    for lv in ("Emergência Nivel 1", "Emergência Nivel 2", "Emergência Nivel 3", "Nível de Alerta", "Sem emergência"):
        if by.get(lv):
            parts.append(f"{by[lv]} {_lvl(lv).lower()}")
    # Só o que o SIGBM mostra: nível declarado e PAEBM por barragem. PAEBM depende da classificação de
    # risco e dano (PNSB), não do nível de emergência, então a frase não afirma relação entre os dois.
    quiet = all("Sem emergência" in (x.get("level") or "") for x in dams) if dams else False
    n_paebm = sum(1 for x in dams if x.get("paebm"))
    _quiet_line = ""
    if quiet:
        pa = (f"{n_paebm} têm PAEBM (plano de ação emergencial) e {len(dams) - n_paebm} não"
              if 0 < n_paebm < len(dams) else
              (f"todas as {len(dams)} têm PAEBM" if n_paebm else "nenhuma tem PAEBM"))
        _quiet_line = ('<div class="dmid" style="margin-top:18px;font-size:19px">Nenhuma destas tem nível de '
                       f'emergência declarado no SIGBM. {pa}.</div>')
    body = f"""<div class="dbody">
    <div class="dkick">as demais do raio de {radius.get('km') or 150} km</div>
    <div class="dtitle">O RESTO<br><span class="acc">DO RAIO</span></div>
    <div class="rows spread">{"".join(rows)}</div>
    {_quiet_line}
    {_chipband(band, "como estão as demais")}
    <div class="dnote">{esc(str(radius.get('total') or 0))} barragens no raio: {esc(" · ".join(parts))}</div>
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def _urgent_block(cache_dir):
    """Colagem com as barragens mais urgentes do país: foto oficial do MPMG ou o mapa do lugar."""
    reg = _registry()
    items = (reg.get("country_urgent") or [])[:3]
    cards, credits = [], set()
    for i, it in enumerate(items):
        # POSTS_NO_MPMG=1 pula a foto do MPMG (rede que não alcança o site) e usa o mapa direto
        pic = None if os.environ.get("POSTS_NO_MPMG") else mpmg_photo(it.get("mpmg_url"), cache_dir, it.get("name") or "")
        if pic:
            credits.add("Fotos: MPMG")
        else:
            pic = map_tile(it.get("lat"), it.get("lon"), cache_dir)
            if pic:
                credits.add("Mapas: © OpenStreetMap")
        img = f'<div class="upic" style="background-image:url({pic["path"].as_uri()})"></div>' if pic else '<div class="upic"></div>'
        rot = (-2.2, 1.6, -1.1)[i % 3]
        cards.append(f"""<div class="ucard" style="transform:rotate({rot}deg)">{img}
      <div class="uname">{esc(_short_dam(it.get("name")))}</div>
      <div class="umeta">{esc(_city(it.get("municipality")))}/{esc(it.get("uf"))} · {esc(_lvl(it.get("level")))}</div></div>""")
    if not cards:
        return "", ""
    block = f"""<div class="urgent"><span class="uh">as mais urgentes do país</span><div class="ugrid">{"".join(cards)}</div></div>"""
    return block, " · ".join(sorted(credits))


def page_dams_national(ev, label, photo, total, history_note="", cache_dir=None, no=6):
    """Página 5: o quadro nacional do boletim e o que mudou."""
    reg = _registry()
    counts = reg.get("counts") or {}
    board = load("dam-board.json")
    by = counts.get("by_level") or {}
    cells = [("EMERGÊNCIA 3", by.get("Emergência Nivel 3", 0), RED), ("EMERGÊNCIA 2", by.get("Emergência Nivel 2", 0), RED),
             ("EMERGÊNCIA 1", by.get("Emergência Nivel 1", 0), RED), ("ALERTA", by.get("Nível de Alerta", 0), YELLOW)]
    brk = "".join(f'<div class="c"><span class="v" style="color:{c}">{v}</span><span class="k">{k}</span></div>' for k, v, c in cells)
    until = _br(board.get("data_until"))
    urgent, ucredit = _urgent_block(cache_dir) if cache_dir else ("", "")
    ca = (reg.get("country_alert") or {}).get("dams") or []
    st = {}
    for x in ca:
        st[x.get("uf") or "—"] = st.get(x.get("uf") or "—", 0) + 1
    top_states = sorted(st.items(), key=lambda kv: -kv[1])[:5]
    st_rows = "".join(f'<div class="sl"><span>{esc(uf)}</span><b>{n}</b></div>' for uf, n in top_states)
    nat_band = []
    if top_states:
        nat_band.append(f"{top_states[0][0]} e {top_states[1][0]} somam {top_states[0][1] + top_states[1][1]}" if len(top_states) > 1 else "")
    nat_band += [f"{len(st)} estados", "1 em emergência 3", f"{sum(1 for x in ca if (x.get('level') or '').startswith('Emergência'))} em emergência"]
    st_card = (f'<div class="sgc natcard"><div class="sn" style="margin-top:0">as 75 por estado · 5 com mais</div>'
               f'{st_rows}<div class="sl" style="border-bottom:0"><span>estados</span><b>{len(st)}</b></div></div>') if st_rows else ""
    body = f"""{urgent}<div class="dbody" style="top:392px">
    <div class="dkick">no brasil · mineração</div>
    <div class="natrow"><div>
      <div class="bignum">{esc(str(counts.get("alert_or_emergency") or board.get("national_alert_or_emergency") or ""))}</div>
      <div class="biglab">barragens em alerta<br>ou emergência no país</div>
    </div>{st_card}</div>
    <div class="bigbreak">{brk}</div>
    <div class="bigsrc">números do SIGBM em {esc(_br((reg.get('source') or {}).get('updated_at') or ''))} · as outras {int(counts.get("registered") or 0) - int(counts.get("alert_or_emergency") or 0)} cadastradas estão sem emergência</div>
    {_chipband(nat_band, "o país em números")}
    <div class="bignote"><b>{esc(str(counts.get("registered") or board.get("registered") or ""))}</b> barragens de mineração cadastradas no SIGBM.
      No boletim da ANM de novembro de 2026, com dados até {esc(until)}, eram <b>60 em emergência 1 e 9 em alerta</b>; agora são 59 e 10.
      {esc(history_note)}</div>
  </div>"""
    stamp = _foot_stamp(ev) + ((" · " + ucredit) if ucredit else "")
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=stamp)


def page_dams_legend(ev, label, photo, total, no=7):
    """Página 6: como ler o boletim."""
    defs = [("NÍVEL DE EMERGÊNCIA", "Situação declarada pelo empreendedor e reconhecida pela ANM. Vai de 1 a 3, e o 3 é o mais grave."),
            ("PNSB", "Política Nacional de Segurança de Barragens, a lei que define os critérios de risco e de dano."),
            ("DCE", "Declaração de condição de estabilidade, que o empreendedor entrega à ANM duas vezes por ano."),
            ("PAEBM", "Plano de ação emergencial para barragens de mineração, exigido conforme o risco."),
            ("ARB", "Área de resíduos de bauxita: onde fica a lama do processamento da bauxita da Alcoa, em Poços de Caldas."),
            ("SIGBM", "Sistema de gestão de barragens de mineração da ANM, de onde saem os números desta peça."),
            ("MPMG", "Promotoria que acompanha a descaracterização das barragens e publica volume e prazo de cada ARB."),
            ("DME", "Empresa que mede toda semana o nível de Bortolan e do Cipó, os reservatórios de água da cidade.")]
    rows = "".join(f'<div class="def"><span class="t">{esc(k)}</span><span class="d">{esc(v)}</span></div>' for k, v in defs)
    reg = _registry()
    upd = _br((reg.get("source") or {}).get("updated_at") or "")
    body = f"""<div class="dbody">
    <div class="dkick">como ler este boletim</div>
    <div class="dtitle">O QUE CADA<br>CAMPO <span class="acc">QUER DIZER</span></div>
    <div class="defs">{rows}</div>
    {_chipband(["SIGBM/ANM", "boletim ANM nov/2026", "MPMG", "DME", "FEAM/SNISB"], "quem publica o quê")}
    <div class="where2">
      <div><span class="k">Cadastro público</span>app.anm.gov.br/SIGBM/Publico</div>
      <div><span class="k">Boletim mensal</span>gov.br/anm · barragens de mineração</div>
    </div>
    <div class="dnote">CRI e DPA estão explicados na página 2 · Fonte: <b>ANM · SIGBM</b>, dados abertos de {esc(upd or "—")}, e o boletim de novembro de 2026.</div>
  </div>"""
    return _chrome(ev, label, photo, no, total, body, deep=True, foot_extra=_foot_stamp(ev))


def dam_history(out_dir, ev):
    """Compara com o boletim da rodada anterior e descreve a mudança, quando houver."""
    f = Path(out_dir) / ".cache" / "dam-history.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    dams = (ev.get("data") or {}).get("dams") or []
    now = {"data_until": (ev.get("data") or {}).get("data_until"),
           "levels": {d.get("name"): d.get("level") for d in dams}}
    note = ""
    if f.exists():
        try:
            prev = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
        if prev.get("data_until") and prev["data_until"] != now["data_until"]:
            changes = [f"{n} passou de {prev['levels'].get(n)} para {lv}" for n, lv in now["levels"].items()
                       if n in (prev.get("levels") or {}) and prev["levels"][n] != lv]
            note = ("Mudou desde o boletim de " + str(prev["data_until"]) + ": " + "; ".join(changes) + ".") if changes \
                else ("Nenhum nível mudou desde o boletim de " + str(prev["data_until"]) + ".")
    f.write_text(json.dumps(now, ensure_ascii=False), encoding="utf-8")
    return note


def build_pages(ev, label, photo, scale=1.0, out_dir=None):
    """Um evento pode virar uma página ou um carrossel."""
    if ev["kind"] == "barragens":
        note = dam_history(out_dir, ev) if out_dir else ""
        reg = _registry()
        cache = (Path(out_dir) / ".cache" / "images") if out_dir else None
        builders = [("capa", lambda t, n: page_cover(ev, label, photo, total=t, scale=scale)),
                    ("fichas", lambda t, n: page_dams_detail(ev, label, photo, t, no=n)),
                    ("alcoa", lambda t, n: page_dams_alcoa(ev, label, photo, t, no=n))]
        if (reg.get("radius") or {}).get("dams"):
            builders += [("top10", lambda t, n: page_dams_top(ev, label, photo, t, no=n)),
                         ("outras", lambda t, n: page_dams_others(ev, label, photo, t, no=n))]
        builders += [("brasil", lambda t, n: page_dams_national(ev, label, photo, t, history_note=note, cache_dir=cache, no=n)),
                     ("legenda", lambda t, n: page_dams_legend(ev, label, photo, t, no=n))]
        total = len(builders)
        return [(name, fn(total, i + 1)) for i, (name, fn) in enumerate(builders)]
    if ev["kind"] == "barragens-mudanca":
        builders = [("capa", lambda t, n: page_chg_cover(ev, label, photo, t, no=n, scale=scale)),
                    ("lista", lambda t, n: page_chg_list(ev, label, photo, t, no=n)),
                    ("regiao", lambda t, n: page_chg_region(ev, label, photo, t, no=n)),
                    ("brasil", lambda t, n: page_chg_national(ev, label, photo, t, no=n)),
                    ("aprender", lambda t, n: page_chg_learn(ev, label, photo, t, no=n))]
        total = len(builders)
        return [(name, fn(total, i + 1)) for i, (name, fn) in enumerate(builders)]
    return [("capa", page_cover(ev, label, photo, total=1, scale=scale))]


# ------------------------------------------------------------------------ legenda
HASH_CORE = "#PoçosDeCaldas #ÁguaÉVida #TerrasRaras #BoraPraRua #ZonaSul"
PARTNERS = "@observatorio.vulcao @terravivaaguarara @rara_e_a_vida @earthguardians_br"


def caption(ev):
    """Legenda pronta, no tom do movimento: afirmativa, sem nota de dúvida, com fonte e crédito."""
    d = ev.get("data") or {}
    via = "Via Observatório do Vulcão " + PARTNERS
    if ev["kind"] == "inmet":
        cities = d.get("cities") or []
        cond = (d.get("condition") or "").lower()
        n_muni = d.get("municipalities_total")
        n_states = d.get("states_count")
        if n_muni:
            area = f"que vale para {n_muni:,} municípios".replace(",", ".")
            if n_states:
                area += f" em {n_states} estados"
            first = (f"{d.get('severity', '').upper()}: {cond} atinge {len(cities)} cidades do nosso recorte "
                     f"no Planalto de Poços de Caldas. É um aviso do INMET {area}.")
        else:
            first = (f"{d.get('severity', '').upper()}: {cond} atinge {len(cities)} cidades do nosso recorte "
                     f"no Planalto de Poços de Caldas.")
        lines = [first, ""]
        if ev.get("lead"):
            lines += [ev["lead"], ""]
        if d.get("window"):
            lines.append(f"Vigência: {d['window']}.")
        instr = " ".join(d.get("instructions") or []).strip()
        if instr:
            lines.append(instr)
        tags = "#PoçosDeCaldas #ÁguaÉVida #ZonaSul #Clima"
        if "calor" in cond:
            tags += " #CalorExtremo"
        elif "umidade" in cond:
            tags += " #BaixaUmidade"
        elif "chuva" in cond or "tempestade" in cond:
            tags += " #ChuvaForte"
        elif "vento" in cond:
            tags += " #VentosFortes"
        lines += ["", "Cidades do nosso recorte: " + _cities_line(cities) + ".", "",
                  "Aviso oficial: " + (d.get("url") or "https://avisos.inmet.gov.br"),
                  "Todos os avisos da região, cidade por cidade: https://vulcao.org", "",
                  via, "", tags]
        return "\n".join(lines)
    if ev["kind"] == "barragens-mudanca":
        ch = d.get("changes") or []
        ups = [c for c in ch if c["dir"] == "up"]
        downs = [c for c in ch if c["dir"] == "down"]
        def line(c):
            if c["kind"] == "level":
                return f"{_full_dam(c.get('name') or '')} ({_city(c.get('municipality'))}/{c.get('uf')}): {_lvl(c['before'])} → {_lvl(c['after'])}"
            if c["kind"] in ("cri", "dpa"):
                return f"{_full_dam(c.get('name') or '')}: {c['kind'].upper()} {c['before']} → {c['after']}"
            if c["kind"] == "new":
                return f"{_full_dam(c.get('name') or '')} entrou no cadastro em {_lvl(c['after'])}"
            return f"{_full_dam(c.get('name') or '')} saiu do cadastro"
        reg = _registry()
        counts = reg.get("counts") or {}
        lines = [ev["headline"].capitalize() + ".", "", ev.get("lead") or "", ""]
        if ups:
            lines += ["Agravaram:"] + [line(c) for c in ups] + [""]
        if downs:
            lines += ["Aliviaram:"] + [line(c) for c in downs] + [""]
        others = [c for c in ch if c not in ups and c not in downs]
        if others:
            lines += [line(c) for c in others] + [""]
        lines += [f"No país: {counts.get('registered') or ''} barragens de mineração cadastradas, "
                  f"{counts.get('alert_or_emergency') or ''} em alerta ou emergência.",
                  "Cadastro: " + ((reg.get("source") or {}).get("url") or "https://dadosabertos.anm.gov.br/SIGBM/"),
                  "No carrossel: o que mudou, o raio de 150 km com quem mudou marcado, o quadro do país "
                  "e o que quer dizer mudar de nível.",
                  "Cada barragem, com nível e histórico: https://vulcao.org", "",
                  via, "", HASH_CORE + " #Barragens #Mineração"]
        return "\n".join(lines)
    if ev["kind"] == "barragens":
        dams = d.get("dams") or []
        level = (d.get("level") or "").lower()
        top = [x.get("name", "").replace("Bacia Nestor Figueiredo - BNF", "Bacia Nestor Figueiredo (BNF)").replace("BARRAGEM ", "")
               for x in dams if x.get("level") == d.get("level")]
        until = parse_dt(d.get("data_until"))
        board = load("dam-board.json")
        listed = "; ".join(f"{x.get('name')} ({x.get('level')}, {x.get('city')})" for x in dams)
        return "\n".join([
            f"Barragens em {level} no Planalto de Poços de Caldas.", "",
            f"{_cities_line(top)} estão em {level}. O boletim da ANM acompanha cada barragem, mês a mês.", "",
            f"Na região, mineração: {listed}.",
            "Somam-se 9 barragens de resíduo de bauxita da Alcoa na Zona Sul (ARB 1 a ARB 8), "
            "3 da DME (Cipó, Saturnino de Brito e Bortolan) e a Campo do Meio, da Curimbaba.",
            f"No país são {board.get('registered', '')} barragens de mineração cadastradas, {board.get('national_alert_or_emergency', '')} em alerta ou emergência. "
            f"Dados até {until.strftime('%d/%m/%Y') if until else d.get('data_until', '')}.",
            "", "Boletim: " + (ev["source"].get("url") or ""),
            "Cadastro completo: " + ((_registry().get("source") or {}).get("url") or "https://dadosabertos.anm.gov.br/SIGBM/"),
            "No carrossel: página 2, as três de mineração por dentro (volume, altura, categoria de risco e dano potencial); "
            "página 3, as 9 barragens de resíduo de bauxita da Alcoa e os níveis dos reservatórios da DME; "
            "página 4, as 10 mais críticas num raio de 150 km; página 5, as outras do raio; página 6, o quadro do país "
            "e as mais urgentes; página 7, o que cada campo quer dizer.",
            "Cada barragem, com nível e histórico: https://vulcao.org", "",
            via, "", HASH_CORE + " #Barragens #Mineração",
        ])
    title = d.get("title") or ev["headline"].capitalize()
    dt = parse_dt(ev.get("published_at"))
    off = d.get("official") or ev["source"].get("official")
    vehicle = ev.get("via") or {}
    lines = [title + ("" if title.endswith((".", "!", "?")) else "."), ""]
    if off:
        lines.append(f"Informação oficial do {off['full']}" + (f", de {dt.strftime('%d/%m/%Y')}" if dt else "") + ".")
        if vehicle.get("name"):
            vurl = vehicle.get("url") or ""
            if "news.google.com" in vurl:  # link de agregação: não vai pro post
                vurl = ""
            lines.append(f"Publicada por {vehicle['name']}" + (f": {vurl}" if vurl else ""))
        lines.append("Portal do órgão: " + off["url"])
    else:
        lines.append(f"Fonte: {ev['source']['name']}" + (f", {dt.strftime('%d/%m/%Y')}" if dt else "") + ".")
        if ev["source"].get("url"):
            lines.append("Leia: " + ev["source"]["url"])
    lines += ["", "O Observatório acompanha cada etapa do licenciamento das terras raras no Planalto: https://vulcao.org", "",
              via, "", HASH_CORE + " #Licenciamento"]
    return "\n".join(lines)


# -------------------------------------------------------------------------- render
def chrome_bin():
    for c in [os.environ.get("CHROME_BIN"), "/opt/google/chrome/google-chrome", "google-chrome",
              "google-chrome-stable", "chromium", "chromium-browser"]:
        if not c:
            continue
        try:
            subprocess.run([c, "--version"], capture_output=True, timeout=20, check=True)
            return c
        except (OSError, subprocess.SubprocessError):
            continue
    raise RuntimeError("Chrome não encontrado (defina CHROME_BIN)")


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(33)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", head[16:24])


def shoot(html_path, png_path):
    """Chrome headless fotografa o cartão em 1080x1350 exatos."""
    png_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [chrome_bin(), "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
           "--force-device-scale-factor=1", "--window-size=1080,1350", "--virtual-time-budget=5000",
           "--allow-file-access-from-files", "--default-background-color=08080aff",
           f"--screenshot={png_path}", html_path.as_uri()]
    r = subprocess.run(cmd, capture_output=True, timeout=180)
    if not png_path.exists():
        raise RuntimeError("Chrome não gerou o PNG: " + (r.stderr or b"").decode(errors="ignore")[:400])
    size = png_size(png_path)
    if size != (1080, 1350):
        raise RuntimeError(f"PNG saiu em {size}, esperado (1080, 1350)")
    return size


def to_jpeg(png_path, quality=90):
    """JPEG de cada página: é o formato que a publicação no Instagram aceita (PNG só serve no caminho manual).
    Falha de Pillow não derruba a rodada: sem Pillow, fica só o PNG e o aviso aparece no log."""
    try:
        from PIL import Image
    except ImportError:
        return None
    jpg = png_path.with_suffix(".jpg")
    with Image.open(png_path) as im:
        im.convert("RGB").save(jpg, "JPEG", quality=quality, optimize=True, progressive=True, subsampling=0)
    return jpg


def layout_state(html_path):
    """O próprio Chrome diz se algo estourou o cartão (título, fatos, CTA)."""
    cmd = [chrome_bin(), "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
           "--window-size=1080,1350", "--virtual-time-budget=4000", "--allow-file-access-from-files",
           "--dump-dom", html_path.as_uri()]
    r = subprocess.run(cmd, capture_output=True, timeout=180)
    dom = (r.stdout or b"").decode(errors="ignore")
    m = re.search(r'data-layout="([^"]*)"', dom)
    if not m:
        return "unknown"
    return "ok" if m.group(1) == "ok" else "overflow:" + m.group(1)


def publish_rede(post, text):
    """Rede do Vulcão: só publica com --publish-rede e endpoint/token no ambiente."""
    url = os.environ.get("REDE_API_URL")
    token = os.environ.get("REDE_TOKEN")
    if not (url and token):
        return {"status": "skipped", "reason": "REDE_API_URL/REDE_TOKEN ausentes"}
    payload = json.dumps({"caption": text, "image": post["png"], "source": post["source"]}).encode()
    req = urlrequest.Request(url, data=payload, method="POST",
                             headers={"content-type": "application/json", "authorization": "Bearer " + token})
    with urlrequest.urlopen(req, timeout=30) as r:
        return {"status": "posted", "code": r.status}


# ----------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="Posts 3:4 do Observatório do Vulcão a partir dos dados do site.")
    ap.add_argument("--out", default=str(OUT_DEFAULT), help="pasta de rascunhos (padrão: social-drafts/)")
    ap.add_argument("--date", help="dia do post, AAAA-MM-DD (padrão: hoje em Brasília)")
    ap.add_argument("--only", help="tipos: inmet,barragens,noticia,institucional")
    ap.add_argument("--limit", type=int, default=8,
                    help="máximo de posts nesta rodada (0 = todos; padrão: 8, os de maior prioridade)")
    ap.add_argument("--match", help="só eventos cuja manchete contenha este texto")
    ap.add_argument("--max-age", type=int, default=1,
                    help="idade máxima da manchete, em dias (padrão: 1 = hoje e ontem; use 21 para revisar o acervo)")
    ap.add_argument("--force", action="store_true", help="refaz mesmo que o evento já esteja no índice")
    ap.add_argument("--list", action="store_true", help="só lista os eventos publicáveis")
    ap.add_argument("--keep-html", action="store_true", help="mantém o HTML de cada post para depurar")
    ap.add_argument("--no-jpeg", action="store_true",
                    help="não gera o JPEG de cada página (padrão: gera, é o formato que o Instagram aceita)")
    ap.add_argument("--publish-rede", action="store_true", help="publica na Rede do Vulcão (precisa de REDE_API_URL/REDE_TOKEN)")
    args = ap.parse_args(argv)

    today = datetime.now(BRT)
    day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=BRT) if args.date else today
    label = f"{day.day:02d} {MESES[day.month - 1]} {day.year}"
    out = Path(args.out)
    events = collect_events(only=args.only, max_age_days=args.max_age, today=day)
    if args.match:
        m = args.match.lower()
        events = [e for e in events if m in e["headline"].lower() or m in e["key"].lower()]

    if args.list:
        for e in events:
            print(f"[{e['priority']:>2}] {e['kind']:<13} {e['key'][:44]:<44} {e['headline'][:70]}")
        print(f"\n{len(events)} evento(s) publicável(is)")
        return 0

    out.mkdir(parents=True, exist_ok=True)
    index_path = out / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {"posts": []}
    done = {p["key"] for p in index.get("posts") or []}

    made = []
    for ev in events:
        if args.limit and len(made) >= args.limit:
            break
        if ev["key"] in done and not args.force:
            print(f"· já tem rascunho: {ev['headline'][:60]}")
            continue
        tail = "" if ev["kind"] in ("inmet", "noticia", "institucional") else "-" + hashlib.sha1(ev["key"].encode()).hexdigest()[:6]
        post_id = f"{day:%Y-%m-%d}-{ev['kind']}-{slug(ev['headline'], 38)}{tail}"
        png = out / f"{post_id}.png"
        html = out / f"{post_id}.html"
        photo = fetch_photo(ev, out / ".cache" / "images")
        scale, layout, shots = 1.0, "unknown", []
        for attempt in range(3):
            pages = build_pages(ev, label, photo, scale=scale, out_dir=out)
            shots, clean = [], True
            for idx, (_pname, phtml) in enumerate(pages):
                html.write_text(phtml, encoding="utf-8")
                target = out / (f"{post_id}.png" if len(pages) == 1 else f"{post_id}-{idx + 1}.png")
                size = shoot(html, target)
                jpg = to_jpeg(target) if not args.no_jpeg else None
                state = layout_state(html)
                shots.append((target.name, size, state, jpg.name if jpg else ""))
                if state != "ok":
                    clean = False
            layout = "ok" if clean else "overflow"
            if clean:
                break
            scale *= 0.9
        if layout != "ok":
            print(f"! {post_id}: ainda estoura depois de encolher — revise o texto do evento")
        text = caption(ev)
        (out / f"{post_id}.txt").write_text(text, encoding="utf-8")
        if not args.keep_html:
            html.unlink(missing_ok=True)
        entry = {
            "id": post_id, "key": ev["key"], "kind": ev["kind"], "kicker": ev["kicker"],
            "title": ev["headline"], "date": f"{day:%Y-%m-%d}", "png": shots[0][0],
            "images": [x[0] for x in shots],
            "jpegs": [x[3] for x in shots if x[3]],
            "caption_file": f"{post_id}.txt", "caption": text,
            # números com o rótulo colado em cada um: quem consome o índice (painel, fila, outro agente)
            # não tem como confundir o total do país com o recorte da região.
            "numbers": [{"value": str(v), "label": l} for v, l in (ev.get("numbers") or [])],
            "facts": [{"label": a, "value": b} for a, b in (ev.get("facts") or [])],
            "source": ev["source"], "size": list(shots[0][1]), "layout": layout,
            "photo": (photo["credit"] if photo else ""), "status": "draft",
            "created_at": datetime.now(BRT).isoformat(timespec="seconds"),
        }
        if args.publish_rede:
            entry["rede"] = publish_rede(entry, text)
        made.append(entry)
        index["posts"] = [entry] + [p for p in index.get("posts") or [] if p.get("key") != ev["key"]]
        print(f"+ {' + '.join(x[0] for x in shots)}  ({ev['kind']}, {len(shots)} pág.)")

    index["generated_at"] = datetime.now(BRT).isoformat(timespec="seconds")
    index["note"] = "Rascunhos. Nada é publicado sozinho: o dono posta. Rede só com --publish-rede e endpoint configurado."
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n{len(made)} post(s) em {out} · índice: {index_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
