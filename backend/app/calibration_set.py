"""Calibracion del clasificador con el piloto de senales (D-09).

El piloto de 45 senales (semilla 2000), evaluado por Diana Segura y Lorena
Merchan, dejo un archivo de calibracion (`calibracion_eh_vN.json`) con:

- una instruccion sugerida para el prompt,
- las reglas acordadas y propuestas (R-01 a R-16),
- los catalogos (sirve, motivo de descarte, cluster, tipologia, condicion),
- ejemplos completos, ejemplos parciales y senales excluidas.

Este modulo lo lee y arma el bloque que recibe la IA al clasificar:

- Los ejemplos completos van enteros como ejemplos resueltos (few-shot).
- De los parciales solo se usan los campos que no son null.
- Los excluidos no se usan.

El archivo vigente es un parametro (`calibration_file` en Configuracion >
Inteligencia): para pasar a la v2 basta dejar el archivo nuevo en
`app/data/calibracion/` (o dar su ruta) y elegirlo, sin tocar codigo.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)

CALIBRATION_DIR = Path(__file__).resolve().parent / "data" / "calibracion"
DEFAULT_FILE = "calibracion_eh_v1.json"

# Campos de un ejemplo, en el orden y con el rotulo que ve la IA.
_FIELDS = (
    ("senal", "Senal"),
    ("fuente", "Fuente"),
    ("url", "URL"),
    ("sirve", "Sirve"),
    ("motivo_descarte", "Motivo de descarte"),
    ("cluster", "Cluster"),
    ("tipologia", "Tipologia"),
    ("condicion", "Condicion"),
    ("justificacion", "Justificacion"),
)

_cache: dict[tuple[str, float], dict] = {}


def available() -> list[str]:
    """Archivos de calibracion empaquetados, del mas reciente al mas antiguo."""
    if not CALIBRATION_DIR.is_dir():
        return []
    return sorted((p.name for p in CALIBRATION_DIR.glob("calibracion_*.json")), reverse=True)


def resolve(name: str) -> Path | None:
    """Ruta del archivo: un nombre de `app/data/calibracion/` o una ruta completa."""
    name = (name or "").strip()
    if not name:
        return None
    candidate = Path(name)
    if not candidate.is_absolute():
        candidate = CALIBRATION_DIR / candidate.name
    return candidate if candidate.is_file() else None


def load(name: str) -> dict:
    """Contenido del archivo de calibracion, o {} si no existe o no se puede leer."""
    path = resolve(name)
    if path is None:
        return {}
    key = (str(path), path.stat().st_mtime)
    if key not in _cache:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("No se pudo leer la calibracion %s: %s", path, exc)
            return {}
        if not isinstance(data, dict):
            return {}
        _cache.clear()
        _cache[key] = data
    return _cache[key]


def _example_lines(example: dict, *, partial: bool) -> list[str]:
    lines = []
    for key, label in _FIELDS:
        value = example.get(key)
        if value is None or (partial and value == ""):
            continue
        lines.append(f"  {label}: {str(value)[:300]}")
    return lines


def examples_text(data: dict, *, limit: int | None = None) -> str:
    """Ejemplos resueltos: completos enteros y parciales solo con sus campos definidos."""
    blocks: list[str] = []
    for example in data.get("ejemplos") or []:
        if isinstance(example, dict):
            blocks.append("\n".join([f"- Ejemplo {example.get('id', '')}", *_example_lines(example, partial=False)]))
    for example in data.get("ejemplos_parciales") or []:
        if isinstance(example, dict):
            lines = _example_lines(example, partial=True)
            if lines:
                blocks.append("\n".join([f"- Ejemplo parcial {example.get('id', '')} (solo los campos conocidos)", *lines]))
    if limit is not None:
        blocks = blocks[:limit]
    return "\n".join(blocks)


def rules_text(data: dict) -> str:
    lines = []
    for rule in data.get("reglas") or []:
        if not isinstance(rule, dict):
            continue
        lines.append(f"- {rule.get('id', '')} [{rule.get('campo', '')}, {rule.get('estado', '')}]: {rule.get('regla', '')}")
    return "\n".join(lines)


def catalogs_text(data: dict) -> str:
    catalogs = data.get("catalogos") or {}
    return "\n".join(f"- {name}: {'; '.join(str(v) for v in values)}" for name, values in catalogs.items() if values)


def instruction(data: dict) -> str:
    return str(data.get("instruccion_sugerida_para_el_prompt") or "").strip()


def prompt_block(data: dict) -> str:
    """Bloque de calibracion que se antepone a la consulta de clasificacion."""
    if not data:
        return ""
    parts = [f"Calibracion vigente: {data.get('version', '')} ({data.get('fecha', '')})."]
    rules = rules_text(data)
    if rules:
        parts.append("Reglas del IETS (aplicalas en el orden de la instruccion):\n" + rules)
    catalogs = catalogs_text(data)
    if catalogs:
        parts.append("Catalogos de la calibracion:\n" + catalogs)
    examples = examples_text(data)
    if examples:
        parts.append("Ejemplos resueltos por el equipo (criterio vigente):\n" + examples)
    return "\n\n".join(parts)


def describe(name: str) -> dict:
    """Resumen para la interfaz: archivo vigente, version y cuantos ejemplos y reglas trae."""
    data = load(name)
    return {
        "file": name or "",
        "available": available(),
        "loaded": bool(data),
        "version": str(data.get("version") or "") if data else "",
        "date": str(data.get("fecha") or "") if data else "",
        "rules": len(data.get("reglas") or []) if data else 0,
        "examples": len(data.get("ejemplos") or []) if data else 0,
        "partial_examples": len(data.get("ejemplos_parciales") or []) if data else 0,
        "excluded": len(data.get("excluidos") or []) if data else 0,
    }
