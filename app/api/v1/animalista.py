"""
El Viajero Animalista — API de noticias (primera fase: Cataluña).

Lee `animalista_db.NOTICIAS`, una base de datos aparte dentro del mismo MySQL
que events_db; no toca ninguna tabla de KM0. La tabla la rellena
`scripts/animalista/publicar_noticias.py` con lo que recoge
`scripts/animalista/crawl_noticias.py`. Si la base de datos no existe todavía,
los endpoints responden 503 y el resto de la API sigue igual.

Solo se sirven las noticias vigentes (10 días desde su publicación; los eventos,
hasta que terminan). Con el volumen de esta fase (decenas de noticias) los
filtros por animal, tema y lugar se aplican en memoria.
"""

import json
import logging
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import ORJSONResponse, Response
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.services import db_service

logger = logging.getLogger(__name__)
limiter = Limiter(key_func=get_remote_address)
router = APIRouter(prefix="/animalista")

DB = os.getenv("ANIMALISTA_DB_NAME", "animalista_db")
if not re.fullmatch(r"[A-Za-z0-9_]+", DB):  # se interpola en el SQL: solo un identificador simple
    raise RuntimeError("ANIMALISTA_DB_NAME no es un nombre de base de datos válido")

_NO_DISPONIBLE = HTTPException(
    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    detail="Las noticias de El Viajero Animalista no están disponibles todavía",
)


def _norm(s: Optional[str]) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


async def _vigentes() -> List[Dict[str, Any]]:
    try:
        async with db_service.get_connection() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    f"SELECT n.Datos, n.Imagen_URL, i.ID_Noticia IS NOT NULL "
                    f"FROM `{DB}`.`NOTICIAS` n LEFT JOIN `{DB}`.`NOTICIA_IMAGENES` i ON i.ID_Noticia = n.ID_Noticia "
                    f"WHERE n.Fecha_Vigencia >= CURDATE() "
                    f"ORDER BY n.Fecha_Publicacion DESC, n.Fecha_Creacion DESC, n.ID_Noticia"
                )
                rows = await cursor.fetchall()
    except Exception as e:  # base de datos o tabla sin crear, o sin permiso
        logger.warning("animalista: no se pudo leer %s.NOTICIAS: %s", DB, e)
        raise _NO_DISPONIBLE
    out = []
    for datos, imagen_url, tiene_generada in rows:
        n = json.loads(datos) if isinstance(datos, (str, bytes)) else dict(datos)
        n["_imagen_fuente"] = imagen_url
        n["_imagen_generada"] = bool(tiene_generada)
        out.append(n)
    return out


def _publica(n: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """Ficha tal como sale por la API: sin el bloque interno y con la imagen resuelta."""
    n = dict(n)
    fuente = n.pop("_imagen_fuente", None)
    generada = n.pop("_imagen_generada", False)
    n.pop("interno", None)
    if fuente:
        n["imagen_url"], n["imagen_origen"] = fuente, "fuente"
    elif generada:
        # Detrás del proxy de Railway la petición llega por http: la URL pública se arma con las cabeceras reenviadas
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
        n["imagen_url"], n["imagen_origen"] = f"{proto}://{host}/api/v1/animalista/imagenes/{n['id']}.jpg", "ia"
    else:
        n["imagen_url"], n["imagen_origen"] = None, None
    return n


@router.get("/noticias", response_class=ORJSONResponse, summary="Noticias de El Viajero Animalista")
@limiter.limit("100/minute")
async def listar_noticias(
    request: Request,
    tipo: Optional[str] = Query(None, description="NOTICIA, EVENTO, INICIATIVA o CAMPANA"),
    animal: Optional[str] = Query(None, description="Slug de animal, p. ej. 'perros'"),
    tema: Optional[str] = Query(None, description="Slug de tema, p. ej. 'adopcion-proteccion'"),
    provincia: Optional[str] = Query(None, description="Nombre de la provincia, p. ej. 'Girona'"),
    municipio: Optional[str] = Query(None, description="Código INE de cinco cifras, p. ej. '08121'"),
    q: Optional[str] = Query(None, description="Texto libre en título, resumen y etiquetas"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Dict[str, Any]:
    """Noticias vigentes, de la más reciente a la más antigua."""
    noticias = await _vigentes()
    prov, texto = _norm(provincia), _norm(q)

    def pasa(n):
        if tipo and n.get("tipo") != tipo.upper():
            return False
        if animal and animal not in (n.get("animales") or []):
            return False
        if tema and tema not in (n.get("temas") or []):
            return False
        lugares = n.get("lugares") or []
        if municipio and not any(l.get("codigo_ine") == municipio for l in lugares):
            return False
        if prov and not any(prov in (_norm(l.get("provincia")), _norm(l.get("nombre"))) for l in lugares):
            return False
        if texto and texto not in _norm(" ".join([n.get("titulo") or "", n.get("resumen") or ""] + (n.get("etiquetas") or []))):
            return False
        return True

    filtradas = [n for n in noticias if pasa(n)]
    return {
        "data": [_publica(n, request) for n in filtradas[offset:offset + limit]],
        "total": len(filtradas),
        "limit": limit,
        "offset": offset,
    }


@router.get("/noticias/{noticia_id}", response_class=ORJSONResponse, summary="Una noticia de El Viajero Animalista")
@limiter.limit("100/minute")
async def obtener_noticia(request: Request, noticia_id: str) -> Dict[str, Any]:
    for n in await _vigentes():
        if n.get("id") == noticia_id:
            return _publica(n, request)
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Noticia no encontrada")


@router.get("/filtros", response_class=ORJSONResponse, summary="Valores de filtro con noticias vigentes")
@limiter.limit("100/minute")
async def filtros(request: Request) -> Dict[str, Any]:
    """Tipos, animales, temas, provincias y municipios que tienen alguna noticia vigente, con su recuento."""
    noticias = await _vigentes()

    def contar(valores):
        c: Dict[str, int] = {}
        for v in valores:
            c[v] = c.get(v, 0) + 1
        return [{"valor": k, "noticias": v} for k, v in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))]

    municipios: Dict[str, Dict[str, Any]] = {}
    for n in noticias:
        for l in n.get("lugares") or []:
            if l.get("nivel") == "MUNICIPIO":
                m = municipios.setdefault(l["codigo_ine"], {"codigo_ine": l["codigo_ine"], "nombre": l["nombre"], "provincia": l.get("provincia"), "noticias": 0})
                m["noticias"] += 1
    return {
        "total": len(noticias),
        "tipos": contar(n.get("tipo") for n in noticias),
        "animales": contar(a for n in noticias for a in n.get("animales") or []),
        "temas": contar(t for n in noticias for t in n.get("temas") or []),
        "provincias": contar(p for n in noticias for p in {l.get("provincia") for l in n.get("lugares") or [] if l.get("provincia")}),
        "municipios": sorted(municipios.values(), key=lambda m: (-m["noticias"], m["nombre"])),
    }


@router.get("/imagenes/{nombre}", summary="Imagen generada de una noticia")
async def imagen(nombre: str) -> Response:
    noticia_id = nombre.rsplit(".", 1)[0]
    try:
        async with db_service.get_connection() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(f"SELECT Mime, Bytes FROM `{DB}`.`NOTICIA_IMAGENES` WHERE ID_Noticia = %s", (noticia_id,))
                row = await cursor.fetchone()
    except Exception as e:
        logger.warning("animalista: no se pudo leer la imagen %s: %s", noticia_id, e)
        raise _NO_DISPONIBLE
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Imagen no encontrada")
    return Response(content=bytes(row[1]), media_type=row[0], headers={"Cache-Control": "public, max-age=86400"})
