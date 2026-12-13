"""The demonstration-town script writes nothing on a rehearsal."""

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from nueva_poblacion_demo import (  # noqa: E402
    SHOP_WARNING,
    add_to_cron,
    setup_demo_population,
)

_TODAY = date(2026, 12, 13)


def _cron(path: Path, names: list[str]) -> Path:
    path.write_text(
        json.dumps({"poblaciones": names, "modelo": "gpt-4.1-mini"}, indent=2),
        encoding="utf-8",
    )
    return path


def test_rehearsal_does_not_write_and_a_second_pass_does_not_duplicate(tmp_path):
    cron = _cron(tmp_path / "ingest_cron.json", ["Malgrat de Mar"])
    registry = tmp_path / "poblaciones-de-demo.md"
    fuentes = tmp_path / "Blanes.json"
    fuentes.write_text(
        json.dumps(
            {
                "poblacion": "Blanes",
                "codigos_postales": ["17300"],
                "fuentes": [{"tipo": "FUENTE_OFICIAL", "url": "https://example.test"}],
            }
        ),
        encoding="utf-8",
    )
    imported: list[bool] = []

    def import_fn(path: Path, *, dry_run: bool) -> str:
        imported.append(dry_run)
        return f"  sources: {'dry-run' if dry_run else 'imported'} {path.name}"

    ingest_calls: list[str] = []

    dry = setup_demo_population(
        poblacion="Blanes",
        fuentes=fuentes,
        apply=False,
        import_fn=import_fn,
        ingest_fn=lambda name: ingest_calls.append(name) or "ran",
        cost_fn=lambda _n: 1.2345,
        cron_path=cron,
        registry_path=registry,
        today=_TODAY,
    )
    assert imported == [True]
    assert ingest_calls == []
    assert json.loads(cron.read_text(encoding="utf-8"))["poblaciones"] == [
        "Malgrat de Mar"
    ]
    assert not registry.is_file()
    assert any("Last run for Blanes: $1.2345" in line for line in dry)
    assert any("skipped on dry-run" in line for line in dry)
    assert any(SHOP_WARNING in line for line in dry)

    first = setup_demo_population(
        poblacion="Blanes",
        fuentes=fuentes,
        apply=True,
        import_fn=import_fn,
        ingest_fn=None,
        cost_fn=lambda _n: None,
        cron_path=cron,
        registry_path=registry,
        today=_TODAY,
    )
    assert imported == [True, False]
    assert json.loads(cron.read_text(encoding="utf-8"))["poblaciones"] == [
        "Malgrat de Mar",
        "Blanes",
    ]
    assert "| Blanes | 17300 | 2026-12-13 | 2027-01-27 |" in registry.read_text(
        encoding="utf-8"
    )
    assert any("not launched" in line for line in first)

    again = setup_demo_population(
        poblacion="Blanes",
        fuentes=fuentes,
        apply=True,
        import_fn=import_fn,
        ingest_fn=None,
        cron_path=cron,
        registry_path=registry,
        today=_TODAY,
    )
    assert json.loads(cron.read_text(encoding="utf-8"))["poblaciones"] == [
        "Malgrat de Mar",
        "Blanes",
    ]
    assert any("already in" in line for line in again)
    assert registry.read_text(encoding="utf-8").count("| Blanes |") == 1


def test_missing_sources_are_said_and_the_rest_continues(tmp_path):
    cron = _cron(tmp_path / "ingest_cron.json", ["Malgrat de Mar"])
    registry = tmp_path / "poblaciones-de-demo.md"
    missing = tmp_path / "no-existe.json"
    lines = setup_demo_population(
        poblacion="Tossa de Mar",
        fuentes=missing,
        apply=True,
        import_fn=lambda *_a, **_k: "should not run",
        ingest_fn=None,
        cron_path=cron,
        registry_path=registry,
        today=_TODAY,
    )
    assert any("missing" in line for line in lines)
    assert json.loads(cron.read_text(encoding="utf-8"))["poblaciones"][-1] == (
        "Tossa de Mar"
    )
    assert "already in" in add_to_cron("Tossa de Mar", cron, apply=True)
