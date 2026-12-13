"""Register a municipality in the events pipeline for a 45-day demo.

Usage:

    python scripts/nueva_poblacion_demo.py --poblacion "Blanes" --fuentes scripts/fuentes/Blanes.json
    python scripts/nueva_poblacion_demo.py --poblacion "Blanes" --fuentes scripts/fuentes/Blanes.json --apply

Chains the source import and the daily cron list. The first ingest spends
OpenAI money: this script warns and does not launch it unless --ingest is
also passed. Without --apply it writes nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

DEMO_DAYS = 45
CRON_PATH = Path(__file__).resolve().parent / "ingest_cron.json"
REGISTRY = (
    Path(__file__).resolve().parents[2]
    / "Docs"
    / "marketing"
    / "piloto"
    / "demo"
    / "poblaciones-de-demo.md"
)
REGISTRY_HEADER = """# Poblaciones de demostración (45 días)

Registro manual. El apagado aún no es automático.

| Población | CP | Alta | Fin |
| --- | --- | --- | --- |
"""
SHOP_WARNING = (
    "No des de alta comercios en esta población mientras sea de demostración"
)


def registry_line(name: str, postal_code: str, start: date) -> str:
    end = start + timedelta(days=DEMO_DAYS)
    return f"| {name} | {postal_code} | {start.isoformat()} | {end.isoformat()} |"


def append_registry(
    path: Path, name: str, postal_code: str, start: date, *, apply: bool
) -> str:
    line = registry_line(name, postal_code, start)
    if not apply:
        return f"  registry: would add {line}"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else REGISTRY_HEADER
    if line in text.splitlines():
        return f"  registry: already listed ({name} {postal_code})"
    if not text.endswith("\n"):
        text += "\n"
    path.write_text(text + line + "\n", encoding="utf-8")
    return (
        f"  registry: added {name} until "
        f"{(start + timedelta(days=DEMO_DAYS)).isoformat()}"
    )


def add_to_cron(poblacion: str, path: Path, *, apply: bool) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    names = list(data.get("poblaciones") or [])
    if poblacion in names:
        return f"  cron: {poblacion} already in {path.name}"
    if not apply:
        return f"  cron: would add {poblacion} to {path.name}"
    names.append(poblacion)
    data["poblaciones"] = names
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return f"  cron: added {poblacion} to {path.name}"


def last_ingest_cost(poblacion: str, fetch) -> str:
    """``fetch`` returns the last USD amount or None (no spend yet)."""
    amount = fetch(poblacion)
    if amount is None:
        return (
            f"  ingest: OpenAI spend. No previous run for {poblacion} in INGESTA_COSTES"
        )
    return f"  ingest: OpenAI spend. Last run for {poblacion}: ${amount:.4f}"


def postal_from_seed(path: Path) -> str:
    seed = json.loads(path.read_text(encoding="utf-8"))
    codes = seed.get("codigos_postales") or []
    return str(codes[0]) if codes else ""


def setup_demo_population(
    *,
    poblacion: str,
    fuentes: Path,
    apply: bool,
    import_fn,
    ingest_fn=None,
    cost_fn=None,
    cron_path: Path = CRON_PATH,
    registry_path: Path = REGISTRY,
    today: date | None = None,
) -> list[str]:
    """Import sources and list the town on the cron. Ingest is opt-in."""
    start = today or date.today()
    lines: list[str] = []
    postal = ""
    if not fuentes.is_file():
        lines.append(f"  sources: missing {fuentes}; continuing without them")
    else:
        postal = postal_from_seed(fuentes)
        imported = import_fn(fuentes, dry_run=not apply)
        lines.append(imported or f"  sources: {'written' if apply else 'dry-run'} {fuentes.name}")
    lines.append(last_ingest_cost(poblacion, cost_fn or (lambda _n: None)))
    if ingest_fn is None:
        lines.append(
            "  ingest: not launched (add --ingest to run ingest_all; it spends OpenAI)"
        )
    elif apply:
        lines.append(ingest_fn(poblacion))
    else:
        lines.append("  ingest: skipped on dry-run")
    lines.append(add_to_cron(poblacion, cron_path, apply=apply))
    lines.append(f"  {SHOP_WARNING}")
    lines.append(
        append_registry(
            registry_path, poblacion, postal or "—", start, apply=apply
        )
    )
    return lines


def _cost_from_db(poblacion: str):
    try:
        from ingest_all import get_connection, resolve_ingest_target
    except ImportError:
        return None
    target = resolve_ingest_target(_TARGET)
    conn = get_connection(target)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT SUM(c.Coste_USD) AS coste
                FROM INGESTA_COSTES c
                JOIN INGESTA_RUNS r ON r.ID_Run = c.ID_Run
                WHERE c.Poblacion = %s
                GROUP BY r.ID_Run, r.Inicio
                ORDER BY r.Inicio DESC
                LIMIT 1
                """,
                (poblacion,),
            )
            row = cur.fetchone()
        return None if not row else float(row["coste"] if isinstance(row, dict) else row[0])
    except Exception:
        return None
    finally:
        conn.close()


def _import_sources(path: Path, *, dry_run: bool) -> str:
    from import_fuentes import importar

    importar(path, _TARGET, dry_run)
    return f"  sources: {'dry-run' if dry_run else 'imported'} {path.name}"


def _run_ingest(poblacion: str) -> str:
    import ingest_all

    argv = ["ingest_all.py", "--poblacion", poblacion, "--target", _TARGET]
    sys.argv = argv
    ingest_all.main()
    return f"  ingest: ran ingest_all for {poblacion}"


_TARGET = "local"


def main() -> int:
    global _TARGET
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--poblacion", required=True)
    parser.add_argument("--fuentes", required=True)
    parser.add_argument("--target", choices=("local", "railway"), default="local")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="Also run ingest_all (spends OpenAI). Off by default.",
    )
    args = parser.parse_args()
    _TARGET = args.target
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    print(f"Target: {args.target}")
    lines = setup_demo_population(
        poblacion=args.poblacion.strip(),
        fuentes=Path(args.fuentes),
        apply=args.apply,
        import_fn=_import_sources,
        ingest_fn=_run_ingest if args.ingest else None,
        cost_fn=_cost_from_db,
    )
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
