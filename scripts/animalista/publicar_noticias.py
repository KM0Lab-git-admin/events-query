"""
publicar_noticias.py — Carga `noticias.json` en animalista_db.NOTICIAS.

Es el paso que publica: lo que se carga aquí es lo que sirve
`/api/v1/animalista/noticias`. Crea la base de datos y las tablas si faltan
(SQL/animalista/noticias_mvp.sql), inserta o actualiza cada noticia y borra las
que han pasado su vigencia (10 días desde la publicación; los eventos, al
terminar). No toca events_db.

Imágenes: la noticia que trae foto la muestra desde la web de origen. Para la
que no trae, se genera una portada con la Images API de OpenAI (mismo modelo,
tamaño y calidad que las portadas de KM0: IMAGE_GEN_MODEL, IMAGE_GEN_SIZE,
IMAGE_GEN_QUALITY) y se guarda en NOTICIA_IMAGENES. Cada imagen se genera una
sola vez. `--sin-imagenes` lo desactiva.

USO
---
    python scripts/animalista/publicar_noticias.py --target local
    python scripts/animalista/publicar_noticias.py --target railway     # publica en UAT
    python scripts/animalista/publicar_noticias.py --target railway --dry-run

CONEXIÓN (.env)
---------------
    local:   ANIMALISTA_DB_* o, si faltan, DB_HOST / DB_PORT / DB_USER / DB_PASSWORD
    railway: RAILWAY_DB_HOST / RAILWAY_DB_PORT / RAILWAY_DB_USER / RAILWAY_DB_PASSWORD
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.animalista.db import db_params  # noqa: E402  (carga el .env)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

VIGENCIA_DIAS = 10
IMAGE_GEN_MODEL = os.getenv("IMAGE_GEN_MODEL", "gpt-image-2.6-flare")
IMAGE_GEN_SIZE = os.getenv("IMAGE_GEN_SIZE", "1536x1024")
IMAGE_GEN_QUALITY = os.getenv("IMAGE_GEN_QUALITY", "low")
IMAGE_GEN_MAX_BYTES = 400 * 1024
# Tarifa de gpt-image-2.6 (USD por millón de tokens), la misma que usa scripts/ingest_all.py
USD_M_TEXTO, USD_M_IMAGEN_IN, USD_M_SALIDA = 5.0, 8.0, 30.0


def generar_portada(oai, n: dict):
    """Devuelve (bytes JPEG, coste en USD). Lanza si la API falla."""
    lugar = next((l["nombre"] for l in n.get("lugares") or [] if l.get("principal")), "Catalonia")
    prompt = (f'Editorial news photo illustrating this story about animals in {lugar}, Catalonia, Spain: "{n["titulo"]}". '
              f'About: {n["resumen"][:300]} '
              "Realistic documentary style, natural light, landscape composition, the animals shown calm and well cared for. "
              "No text, no words, no letters, no numbers, no logos, no watermarks. No identifiable real people.")
    resp = oai.images.generate(model=IMAGE_GEN_MODEL, prompt=prompt, size=IMAGE_GEN_SIZE, quality=IMAGE_GEN_QUALITY, n=1)
    contenido = base64.b64decode(resp.data[0].b64_json)
    u = getattr(resp, "usage", None)
    det = getattr(u, "input_tokens_details", None)
    coste = ((getattr(det, "text_tokens", 0) or 0) * USD_M_TEXTO + (getattr(det, "image_tokens", 0) or 0) * USD_M_IMAGEN_IN
             + (getattr(u, "output_tokens", 0) or 0) * USD_M_SALIDA) / 1e6 if u else 0.0
    from PIL import Image
    img = Image.open(io.BytesIO(contenido)).convert("RGB")
    for calidad in (85, 75, 65, 55):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=calidad, optimize=True)
        if buf.tell() <= IMAGE_GEN_MAX_BYTES:
            break
    return buf.getvalue(), coste
DB = os.getenv("ANIMALISTA_DB_NAME", "animalista_db")


def conectar(target: str):
    if target == "railway":
        falta = [k for k in ("RAILWAY_DB_HOST", "RAILWAY_DB_PORT", "RAILWAY_DB_USER", "RAILWAY_DB_PASSWORD") if not os.getenv(k)]
        if falta:
            sys.exit(f"Faltan variables en .env: {', '.join(falta)}")
        p = {"host": os.environ["RAILWAY_DB_HOST"], "port": int(os.environ["RAILWAY_DB_PORT"]),
             "user": os.environ["RAILWAY_DB_USER"], "password": os.environ["RAILWAY_DB_PASSWORD"]}
    else:
        p = {k: v for k, v in db_params().items() if k != "database"}
    return pymysql.connect(**p, charset="utf8mb4", autocommit=False, connect_timeout=20)


def vigencia(n: dict) -> date:
    v = date.fromisoformat(n["fecha_publicacion"]) + timedelta(days=VIGENCIA_DIAS)
    ev = n.get("evento") or {}
    for k in ("fecha_fin", "fecha_inicio"):
        try:
            return max(v, date.fromisoformat((ev.get(k) or "")[:10]))
        except ValueError:
            continue
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", choices=["local", "railway"], required=True)
    ap.add_argument("--input", default=str(ROOT / ".animalista" / "noticias.json"))
    ap.add_argument("--dry-run", action="store_true", help="Conecta y cuenta, pero no escribe")
    ap.add_argument("--sin-imagenes", action="store_true", help="No genera portadas para las noticias sin foto")
    ap.add_argument("--max-imagenes", type=int, default=20, help="Tope de portadas generadas por ejecución")
    args = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_]+", DB):
        sys.exit("ANIMALISTA_DB_NAME no es un nombre de base de datos válido")

    noticias = json.load(open(args.input, encoding="utf-8"))["noticias"]
    hoy = date.today()
    vigentes = [n for n in noticias if vigencia(n) >= hoy]
    print(f"{len(noticias)} noticias en el fichero · {len(vigentes)} vigentes · destino {args.target} ({DB})")

    conn = conectar(args.target)
    try:
        with conn.cursor() as cur:
            if args.dry_run:
                cur.execute("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s", (DB,))
                print("dry-run: la base de datos", "ya existe" if cur.fetchone()[0] else "no existe todavía", "· no se escribe nada")
                return
            sql = (ROOT / "SQL" / "animalista" / "noticias_mvp.sql").read_text(encoding="utf-8").replace("`animalista_db`", f"`{DB}`")
            sql = re.sub(r"^\s*--.*$", "", sql, flags=re.M)
            for stmt in (s.strip() for s in sql.split(";")):
                if stmt:
                    cur.execute(stmt)
            for n in vigentes:
                principal = next((l for l in n.get("lugares") or [] if l.get("principal")), None) or {}
                cur.execute(
                    f"""INSERT INTO `{DB}`.`NOTICIAS`
                        (ID_Noticia, Tipo, Titulo, Resumen, Fecha_Publicacion, Fecha_Vigencia, Imagen_URL, Imagen_Origen, Municipio_INE, Provincia, Datos)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON DUPLICATE KEY UPDATE Tipo=VALUES(Tipo), Titulo=VALUES(Titulo), Resumen=VALUES(Resumen),
                          Fecha_Publicacion=VALUES(Fecha_Publicacion), Fecha_Vigencia=VALUES(Fecha_Vigencia),
                          Imagen_URL=VALUES(Imagen_URL), Imagen_Origen=COALESCE(VALUES(Imagen_Origen), Imagen_Origen),
                          Municipio_INE=VALUES(Municipio_INE), Provincia=VALUES(Provincia), Datos=VALUES(Datos)""",
                    (n["id"], n["tipo"], n["titulo"][:255], n["resumen"][:1200], n["fecha_publicacion"], vigencia(n).isoformat(),
                     n.get("imagen_url") if n.get("imagen_origen") == "fuente" else None, n.get("imagen_origen"),
                     principal.get("codigo_ine") if principal.get("nivel") == "MUNICIPIO" else None, principal.get("provincia"),
                     json.dumps(n, ensure_ascii=False)),
                )
            conn.commit()
            sin_foto = [n for n in vigentes if n.get("imagen_origen") != "fuente"]
            cur.execute(f"SELECT ID_Noticia FROM `{DB}`.`NOTICIA_IMAGENES`")
            ya = {r[0] for r in cur.fetchall()}
            pendientes = [n for n in sin_foto if n["id"] not in ya][:args.max_imagenes]
            coste_img = 0.0
            if pendientes and not args.sin_imagenes:
                from openai import OpenAI
                oai = OpenAI(timeout=180, max_retries=2)
                for n in pendientes:
                    try:
                        contenido, coste = generar_portada(oai, n)
                    except Exception as e:  # noqa: BLE001  (una portada fallida no detiene la publicación)
                        print(f"  portada no generada para {n['id']}: {type(e).__name__}: {e}"[:200])
                        continue
                    coste_img += coste
                    cur.execute(f"INSERT INTO `{DB}`.`NOTICIA_IMAGENES` (ID_Noticia, Mime, Bytes) VALUES (%s, 'image/jpeg', %s)", (n["id"], contenido))
                    cur.execute(f"UPDATE `{DB}`.`NOTICIAS` SET Imagen_Origen = 'ia' WHERE ID_Noticia = %s", (n["id"],))
                    conn.commit()
                    print(f"  portada generada para {n['id']} ({len(contenido) // 1024} KB, ${coste:.4f})")
            print(f"sin foto de origen {len(sin_foto)} · portadas ya generadas {len(ya & {n['id'] for n in sin_foto})} · coste de imágenes ${coste_img:.4f}")
            cur.execute(f"DELETE FROM `{DB}`.`NOTICIAS` WHERE Fecha_Vigencia < CURDATE()")
            caducadas = cur.rowcount
            cur.execute(f"SELECT COUNT(*) FROM `{DB}`.`NOTICIAS`")
            total = cur.fetchone()[0]
        conn.commit()
        print(f"cargadas {len(vigentes)} · borradas por caducidad {caducadas} · total en {DB}.NOTICIAS: {total}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
