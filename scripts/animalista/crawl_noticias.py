"""
crawl_noticias.py — Recoge las noticias de El Viajero Animalista (edición Cataluña).

Reutiliza el motor del mockup v2 (`docs/animalista-mockup/crawl_mockup_v2.py`:
captura, robots.txt, lectura de artículos, enriquecimiento con OpenAI, maestro
INE y deduplicación) y cambia solo lo que pide esta fase:

  - fuentes de `scripts/animalista/fuentes/fuentes_cataluna.json`;
  - las consultas de Google News se filtran por título antes de leer nada;
  - se guarda la foto de la noticia (og:image) si la trae;
  - solo se conserva lo que ocurre en Cataluña o afecta a Cataluña;
  - los recursos (páginas fijas) quedan fuera: esta fase es de noticias;
  - el ámbito no se deduce de la sede de quien publica (observación de Sergio);
  - una misma URL no se repite en la lista de fuentes (observación de Sergio).

No escribe en ninguna base de datos: deja `noticias.json`, `run.json` y
`descartes.csv` en la carpeta de trabajo. Publicar es un paso aparte.

USO
---
    python scripts/animalista/crawl_noticias.py                  # pasada completa
    python scripts/animalista/crawl_noticias.py --stop-after capture   # sin gasto en OpenAI*
    python scripts/animalista/crawl_noticias.py --limit 5        # prueba corta

    * salvo los listados sin RSS, que usan una llamada por página.

Requiere OPENAI_API_KEY en el entorno o en events-query/.env.
"""

from __future__ import annotations

import argparse
import csv
import html as html_mod
import importlib.util
import json
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_spec = importlib.util.spec_from_file_location("crawl_v2", ROOT / "docs" / "animalista-mockup" / "crawl_mockup_v2.py")
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

CCAA_CATALUNA = "09"
m.PROMPT_VERSION = "cat-1"
m.ENRICH_SYSTEM += """
10. Sede y territorio. El ámbito y los lugares describen dónde ocurre el hecho o a qué territorio afecta, nunca dónde tiene su sede quien publica ni desde dónde se firma la nota. Una campaña, petición, informe o denuncia dirigida a toda España es ESTATAL y lleva 'lugares' vacío aunque la entidad sea de Madrid o de Barcelona. MUNICIPAL solo si el hecho ocurre en ese municipio o la medida es de ese ayuntamiento.
11. Esta edición cubre Cataluña. Incluye en 'lugares' cada municipio o provincia catalana que el texto cite como lugar del hecho. Si el texto solo nombra una comarca, indica la provincia a la que pertenece."""

# Comarcas y zonas que la prensa catalana cita en lugar del municipio: se suben a su provincia.
COMARCAS = {
    "08": ["Maresme", "Vallès Oriental", "Vallès Occidental", "Vallès", "Bages", "Osona", "Baix Llobregat", "Garraf", "Anoia", "Berguedà",
           "Alt Penedès", "Penedès", "Barcelonès", "Moianès", "Lluçanès", "Àrea Metropolitana de Barcelona", "Collserola", "Montseny"],
    "17": ["Alt Empordà", "Baix Empordà", "Empordà", "Garrotxa", "Selva", "La Selva", "Gironès", "Ripollès", "Pla de l'Estany", "Cerdanya",
           "Costa Brava", "Comarques gironines", "Comarcas de Girona", "Comarcas gerundenses", "Cap de Creus"],
    "25": ["Segrià", "Urgell", "Alt Urgell", "Pla d'Urgell", "Pallars Jussà", "Pallars Sobirà", "Pallars", "Noguera", "Segarra", "Solsonès",
           "Garrigues", "Alta Ribagorça", "Aran", "Val d'Aran", "Vall d'Aran", "Valle de Arán", "Ponent", "Terres de Ponent", "Pirineu de Lleida",
           "Alt Pirineu"],
    "43": ["Terres de l'Ebre", "Tierras del Ebro", "Baix Ebre", "Montsià", "Terra Alta", "Ribera d'Ebre", "Priorat", "Baix Camp", "Alt Camp",
           "Tarragonès", "Conca de Barberà", "Baix Penedès", "Camp de Tarragona", "Delta de l'Ebre", "Delta del Ebro", "Costa Daurada"],
}
for _prov, _nombres in COMARCAS.items():
    for _n in _nombres:
        m.ALIAS.setdefault(m.norm(_n), ("PROVINCIA", _prov))

# Filtro previo, sin coste, para las consultas de Google News: sus resultados
# casan con cualquier palabra de la consulta y la mayoría no son de animales.
KW = re.compile(
    r"(?<![\wà-ÿ])(gos|gossos|gossa|gosses|gats?|gata|gates|animals?|animales|animalista\w*|mascot\w+|protector[ae]s?|fauna|"
    r"veterin\w+|adopci\w+|felin\w+|felí|felins|caní|canina|canins|canino\w*|perr[oa]s?|gat[oa]s?|ocells?|aus|aves|cavalls?|caballos?|"
    r"tortug\w+|dofins?|delfines|senglars?|jabal\w+|llops?|lobos?|óssos|ós bru|osos?|zoo\w*|santuari\w*|maltract\w+|maltrato|"
    r"primats?|primates|voltors?|buitres?|cigonyes?|ratpenats?|abelles|abejas|cabirols?|cérvols?|ciervos?|guineus?|zorros?|"
    r"balenes?|ballenas?|taurons?|tiburones?|rapinyaires|rapaces|amfibis|rèptils|reptiles|serps?|serpientes?|bous|toros|correbous|"
    r"granj\w+|ramad\w+|ovelles|ovejas|porcin\w+|pesta porcina|caça|caza|caçador\w*|cazador\w*)(?![\wà-ÿ])",
    re.I,
)


def es_de_animales(c) -> bool:
    return bool(KW.search(html_mod.unescape(f"{c.get('titulo') or ''} {c.get('descripcion') or ''}")))


_extract_v2 = m.extract_article
_IMG = re.compile(r"<meta\b[^>]*(?:property|name)=[\"'](?:og:image(?::secure_url)?|twitter:image(?::src)?)[\"'][^>]*>", re.I)


def extract_article(url, html):
    out = _extract_v2(url, html)
    img = None
    for tag in _IMG.findall(html[:300000]):
        h = re.search(r"content=[\"']([^\"']+)", tag, re.I)
        if h and h.group(1).strip():
            img = urljoin(url, html_mod.unescape(h.group(1).strip()))
            break
    out["imagen_fuente"] = img if img and img.startswith("http") else None
    # Webs que pintan el texto con JavaScript (3Cat): queda la entradilla de la cabecera, que basta para un resumen
    desc = (out.get("descripcion") or "").strip()
    if (out.get("n_chars") or 0) < 200 and len(desc) >= 80:
        out["cuerpo"] = desc
        out["n_chars"] = 200
        out["solo_entradilla"] = True
    return out


m.extract_article = extract_article


def olvidar_listados(fuentes):
    """Los feeds y listados se vuelven a descargar en cada pasada; artículos y LLM siguen en caché."""
    for f in fuentes:
        url = f.get("rss") if f["modo"] == "rss" else f["url"]
        p = m.CACHE.root / "http" / (m.sha(url) + ".json")
        if p.exists():
            p.unlink()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default=str(ROOT / ".animalista"))
    ap.add_argument("--fuentes", default=str(HERE / "fuentes" / "fuentes_cataluna.json"))
    ap.add_argument("--window", type=int, default=10)
    ap.add_argument("--max-per-source", type=int, default=20)
    ap.add_argument("--limit", type=int, default=None, help="Máximo de artículos a enriquecer (pruebas)")
    ap.add_argument("--stop-after", choices=["capture"], default=None)
    ap.add_argument("--only", default=None, help="IDs de fuente separados por coma (pruebas)")
    args = ap.parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    m.CACHE = m.Cache(work / "cache")
    t0 = datetime.now()

    fuentes = [f for f in json.load(open(args.fuentes, encoding="utf-8"))["fuentes"] if not f.get("excluir")]
    if args.only:
        fuentes = [f for f in fuentes if f["id"] in args.only.split(",")]
    fmap = {f["id"]: f for f in fuentes}
    geo = m.Geo(json.load(open(work / "municipios.json", encoding="utf-8")))
    descartes = defaultdict(list)

    # 1. candidatos
    olvidar_listados(fuentes)
    print(f"== Captura: {len(fuentes)} fuentes, ventana {args.window} días")
    cands, stats = m.collect_candidates(fuentes, args.max_per_source)
    seen = set()
    keep = []
    for c in cands:
        k = c["url"].split("#")[0].rstrip("/")
        if k in seen:
            continue
        seen.add(k)
        f = fmap[c["fuente_id"]]
        if f["modo"] == "google_news" and not es_de_animales(c):
            descartes["TITULO_NO_ANIMALES"].append(c)
        elif m.in_window(c.get("fecha"), args.window) is False:
            descartes["CADUCADO_FEED"].append(c)
        else:
            keep.append(c)
    print(f"   únicos {len(seen)} · a leer {len(keep)} · título sin animales {len(descartes['TITULO_NO_ANIMALES'])} · "
          f"fuera de ventana {len(descartes['CADUCADO_FEED'])}")
    json.dump({"candidatos": keep, "stats": stats}, open(work / "candidatos.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if args.stop_after == "capture":
        print(f"coste hasta ahora: ${m.COST.usd():.3f} ({m.COST.calls} llamadas)")
        return
    if args.limit:
        keep = keep[:args.limit]

    # 2. artículos
    ok = []
    for c in m.fetch_articles(keep):
        if c.get("error") == "ROBOTS":
            descartes["ROBOTS"].append(c)
        elif c.get("http") != 200:
            descartes["HTTP_ERROR"].append(c)
        elif (c.get("n_chars") or 0) < 200:
            descartes["SIN_CONTENIDO"].append(c)
        elif m.in_window(c.get("fecha_meta") or c.get("fecha"), args.window) is False:
            descartes["CADUCADO"].append(c)
        else:
            ok.append(c)
    print(f"== Artículos legibles {len(ok)} · robots {len(descartes['ROBOTS'])} · http {len(descartes['HTTP_ERROR'])} · "
          f"sin texto {len(descartes['SIN_CONTENIDO'])} · caducados {len(descartes['CADUCADO'])}")

    # 3. enriquecimiento
    print(f"== Enriquecimiento con {m.MODEL}")

    def enrich_one(c):
        try:
            return c, m.enrich(c, fmap[c["fuente_id"]]), None
        except Exception as e:  # noqa: BLE001
            return c, None, f"{type(e).__name__}: {e}"[:200]

    enriched = []
    with ThreadPoolExecutor(4) as ex:
        for i, (c, e, err) in enumerate(ex.map(enrich_one, ok), 1):
            if err:
                c["error"] = err
                descartes["ERROR_LLM"].append(c)
            else:
                c["e"] = e
                enriched.append(c)
            if i % 25 == 0:
                print(f"   {i}/{len(ok)} · ${m.COST.usd():.3f}", flush=True)

    # 4. filtros
    contenidos = []
    for c in enriched:
        e = c["e"]
        f = fmap[c["fuente_id"]]
        if not e["relevante"] or e["relevancia"] < 0.6:
            descartes[e.get("motivo_descarte") or "NO_RELEVANTE"].append(c)
            continue
        if e["tipo"] == "RECURSO":
            descartes["RECURSO_FUERA_DE_FASE"].append(c)
            continue
        fecha_pub = e.get("fecha_publicacion") or c.get("fecha_meta") or c.get("fecha")
        if e["tipo"] == "EVENTO" and not e["evento"].get("fecha_inicio"):
            e["tipo"] = "NOTICIA"
        if e["tipo"] == "EVENTO":
            c["estado_evento"] = m.evento_estado(e["evento"])
        if not fecha_pub:
            descartes["SIN_FECHA"].append(c)
            continue
        if m.in_window(fecha_pub, args.window) is False and c.get("estado_evento") not in ("PROXIMO", "EN_CURSO"):
            descartes["CADUCADO"].append(c)
            continue
        hint = geo.resolve_prov(f["provincia_ref"]) if f.get("provincia_ref") else None
        lug = []
        for l in e["lugares"]:
            r = geo.resolve(l, hint)
            if r and not any(x["codigo"] == r["codigo"] and x["nivel"] == r["nivel"] for x in lug):
                r.update(rol=l["rol"], principal=l["principal"])
                lug.append(r)
        en_cat = [x for x in lug if x["ccaa_cod"] == CCAA_CATALUNA]
        # Sin un lugar catalán reconocido solo pasa lo que publica una entidad catalana leída directamente, o un
        # diario catalán si la noticia no es de ámbito estatal; y nunca si cita lugares de fuera.
        entidad_catalana = f["modo"] != "google_news"
        diario_catalan = f["modo"] == "google_news" and not f["id"].startswith("gn-")
        if not en_cat and (lug or not (entidad_catalana or (diario_catalan and e["ambito"] != "ESTATAL"))):
            descartes["FUERA_DE_CATALUNA"].append(c)
            continue
        if en_cat and not any(x["principal"] for x in en_cat):
            en_cat[0]["principal"] = True
        c["lugares"] = en_cat
        c["fecha_pub"] = fecha_pub
        c["publica"] = (c.get("medio") or e.get("publica_nombre") or f["nombre"]) if f["modo"] == "google_news" else f["nombre"]
        url = c.get("url_final") or c["url"]
        c["fuentes"] = [{"medio": c["publica"], "url": url, "principal": True}]
        c["id"] = "va-" + m.sha(url.split("#")[0].rstrip("/"))[:16]
        contenidos.append(c)
    print(f"== Tras filtros: {len(contenidos)}")

    # 5. misma noticia en varios medios: se agrupa y queda una ficha con todas las fuentes, sin repetir URL.
    #    Se fusiona con parecido >= 0,87, o >= 0,80 si además comparten lugar (medido sobre la pasada del 18-12-2026).
    vecs = m.embed([f"{c['e']['titulo']}. {c['e']['resumen']}" for c in contenidos]) if contenidos else []
    grupo = list(range(len(contenidos)))

    def raiz(i):
        while grupo[i] != i:
            grupo[i] = grupo[grupo[i]]
            i = grupo[i]
        return i

    def lugares_de(c):
        return {(l["nivel"], l["codigo"]) for l in c["lugares"]}

    for i in range(len(contenidos)):
        for j in range(i + 1, len(contenidos)):
            a, b = contenidos[i], contenidos[j]
            try:
                dd = abs((date.fromisoformat(a["fecha_pub"][:10]) - date.fromisoformat(b["fecha_pub"][:10])).days)
            except ValueError:
                continue
            if dd > 7:
                continue
            sim = m.cosine(vecs[i], vecs[j])
            if sim >= 0.87 or (sim >= 0.80 and lugares_de(a) & lugares_de(b)):
                grupo[raiz(j)] = raiz(i)
    grupos = defaultdict(list)
    for i in range(len(contenidos)):
        grupos[raiz(i)].append(contenidos[i])
    finales = []
    for miembros in grupos.values():
        # manda la fuente leída directamente; a igualdad, la más relevante y, después, la más reciente
        miembros.sort(key=lambda x: (fmap[x["fuente_id"]]["modo"] == "google_news", -x["e"]["relevancia"], x["fecha_pub"]), reverse=False)
        c = miembros[0]
        urls = {x["url"].rstrip("/") for x in c["fuentes"]}
        for o in miembros[1:]:
            for x in o["fuentes"]:
                if x["url"].rstrip("/") not in urls:
                    urls.add(x["url"].rstrip("/"))
                    c["fuentes"].append({**x, "principal": False})
            c["imagen_fuente"] = c.get("imagen_fuente") or o.get("imagen_fuente")
            c["fecha_pub"] = max(c["fecha_pub"], o["fecha_pub"])
            for l in o["lugares"]:
                if not any(x["codigo"] == l["codigo"] and x["nivel"] == l["nivel"] for x in c["lugares"]):
                    c["lugares"].append({**l, "principal": False})
        finales.append(c)
    finales.sort(key=lambda c: c["fecha_pub"], reverse=True)
    print(f"== Deduplicación: {len(contenidos)} → {len(finales)}")

    # 6. salida
    def salida(c):
        e = c["e"]
        f = fmap[c["fuente_id"]]
        return {
            "id": c["id"], "tipo": e["tipo"], "titulo": e["titulo"], "resumen": e["resumen"],
            "fecha_publicacion": c["fecha_pub"][:10], "idioma_origen": e["idioma_origen"],
            "imagen_url": c.get("imagen_fuente"), "imagen_origen": "fuente" if c.get("imagen_fuente") else None,
            "publica": {"nombre": c["publica"], "grupo": f["grupo"]},
            "organiza": {"nombre": e["organiza_nombre"], "tipo": e["organiza_tipo"]} if e.get("organiza_nombre") else None,
            "ambito": e["ambito"],
            "lugares": [{"nivel": l["nivel"], "codigo_ine": l["codigo"], "nombre": l["nombre"], "provincia": m.PROV[l["provincia_cod"]][0] if l.get("provincia_cod") else None,
                         "rol": l["rol"], "principal": bool(l["principal"])} for l in c["lugares"]],
            "animales": [a["slug"] for a in sorted(e["animales"], key=lambda a: not a["principal"])],
            "temas": [t["slug"] for t in sorted(e["temas"], key=lambda t: not t["principal"])],
            "etiquetas": e["etiquetas"],
            "evento": ({**e["evento"], "estado": c.get("estado_evento")} if e["tipo"] == "EVENTO" else None),
            "campana": e["campana"] if e["tipo"] == "CAMPANA" else None,
            "fuentes": c["fuentes"],
            "interno": {"fuente_id": c["fuente_id"], "relevancia": e["relevancia"], "nota_calidad": e.get("nota_calidad"), "procedencia": e["procedencia"]},
        }

    run = {"id": f"cat-{t0.strftime('%Y%m%d-%H%M')}", "inicio": t0.isoformat(timespec="seconds"), "fin": datetime.now().isoformat(timespec="seconds"),
           "modelo": m.MODEL, "coste_usd": round(m.COST.usd(), 4), "llamadas_llm": m.COST.calls, "tokens_in": m.COST.tin + m.COST.tcached, "tokens_out": m.COST.tout,
           "fuentes": len(fuentes), "fuentes_error": sum(1 for s in stats.values() if s.get("estado") == "ERROR"),
           "candidatos": len(seen), "articulos_leidos": len(ok), "noticias": len(finales), "sin_imagen": sum(1 for c in finales if not c.get("imagen_fuente")),
           "ventana_dias": args.window, "descartes": {k: len(v) for k, v in descartes.items()},
           "por_fuente": {fid: {**st, "aportadas": sum(1 for c in finales if c["fuente_id"] == fid)} for fid, st in stats.items()},
           "por_operacion": dict(m.COST.by_op)}
    json.dump({"generado": run["fin"], "ambito": "Cataluña", "taxonomia": {"tipos": dict(m.TIPOS), "temas": dict(m.TEMAS), "animales": dict(m.ANIMALES)},
               "noticias": [salida(c) for c in finales]}, open(work / "noticias.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(run, open(work / "run.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(work / "descartes.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["motivo", "fuente", "titulo", "url"])
        for motivo, lst in descartes.items():
            for c in lst:
                w.writerow([motivo, c.get("fuente_id"), (c["e"]["titulo"] if c.get("e") else c.get("titulo")) or "", c.get("url")])
    print(f"== {len(finales)} noticias en {work / 'noticias.json'} · sin foto {run['sin_imagen']} · coste ${m.COST.usd():.3f} · {m.COST.calls} llamadas")
    print("   tipos:", dict(Counter(c["e"]["tipo"] for c in finales)))
    print("   descartes:", run["descartes"])


if __name__ == "__main__":
    main()
