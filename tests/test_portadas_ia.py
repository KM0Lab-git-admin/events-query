"""Portadas de la agenda: coste por tokens y una que falle no tumba la carga."""

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingest_all as ia  # noqa: E402


def _evento() -> ia.MergedEvent:
    return ia.MergedEvent(
        id_unico="e" * 32,
        poblacion="Malgrat de Mar",
        cp="08380",
        titulo="Concert a la platja",
        lugar="Passeig Marítim",
        descripcion_larga="",
        direccion_fisica="",
        organizador_nombre="",
        es_gratuito=1,
        precio_euros=None,
        link_inscripcion="",
    )


def test_el_coste_sale_de_los_tokens_de_la_respuesta():
    usage = SimpleNamespace(
        input_tokens_details=SimpleNamespace(text_tokens=100, image_tokens=0),
        output_tokens=1000,
    )
    assert ia._image_gen_coste_usd(usage) == 0.0305


def test_una_portada_que_falla_no_tumba_la_carga(caplog):
    class Boom:
        class images:
            @staticmethod
            def generate(**_kwargs):
                raise RuntimeError("The model 'gpt-image-1-mini' does not exist")

    with caplog.at_level(logging.WARNING):
        content, coste = ia.generar_imagen_ia_evento(Boom(), _evento())
        ia.avisar_eventos_sin_portada(["Malgrat de Mar: Concert a la platja"])

    assert content is None
    assert coste == 0.0
    assert "Evento sin portada: Malgrat de Mar: Concert a la platja" in caplog.text
    assert "1 eventos activos siguen sin imagen" in caplog.text
    assert "Imagen IA no generada" in caplog.text
