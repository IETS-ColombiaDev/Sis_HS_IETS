"""Desduplicacion de senales dentro de la misma fuente (D-02).

En la revision de la matriz, Lorena encontro la misma senal repetida en 10 de 26
fuentes (en Amgen, mas de cuatro veces). La huella de captura (`content_hash`)
se calcula sobre el titulo crudo y la URL, asi que basta un cambio menor entre
corridas (otra URL, una tilde, el simbolo de marca, mayusculas) para que la
misma senal entre de nuevo.

Criterios:

- **La identidad es el nombre normalizado y la fuente.** El nombre es el de la
  tecnologia o, si no hay, el titulo. "La fuente" incluye los otros enlaces
  activos de la misma organizacion (mismo dominio), como ya hacia la captura
  con la huella exacta.
- **Se conserva la primera captura** y se anota la fecha de la ultima y cuantas
  veces se vio. Si la repeticion trae una indicacion que la primera no tenia,
  se agrega, para no perder lo que distingue a las filas de un pipeline.
- **Lo que ya entro duplicado se limpia en la siguiente captura de la fuente,**
  pero solo si nadie lo ha trabajado (ver `worked_ids`): revisada, clasificada,
  editada, con notas o informe, en un ciclo o fusionada. Nunca se borra trabajo
  del equipo.
- **Si una de las copias esta trabajada, esa es la que se conserva,** aunque no
  sea la mas antigua, y las que nadie toco se juntan en ella.

La desduplicacion entre fuentes distintas es otra tarea (D-11).
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import (
    AuditLog,
    CycleTechnology,
    Finding,
    MergeProposal,
    Note,
    RawRecord,
    Recommendation,
    Technology,
)

# Simbolos de marca, incluidas sus formas escritas entre parentesis.
_TRADEMARKS = re.compile(r"[™®©℠]|\((?:tm|r|c|sm)\)", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_AREA_MAX = 300


class FindingLocked(Exception):
    """La senal ya es parte del expediente metodologico y no se puede borrar."""


def name_key(value: str) -> str:
    """Nombre normalizado: minusculas, sin tildes ni simbolos de marca, espacios simples.

    La puntuacion cuenta como espacio, para que "Alinity m HR-HPV" y
    "Alinity m HR HPV" sean la misma senal.
    """
    if not value:
        return ""
    text = _TRADEMARKS.sub(" ", value)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = _NON_ALNUM.sub(" ", text.lower())
    return " ".join(text.split())[:400]


def signal_name(item) -> str:
    """Nombre con el que se identifica una senal (dict de captura o `Finding`)."""
    get = item.get if isinstance(item, dict) else lambda k, d="": getattr(item, k, d)
    return (get("technology", "") or "").strip() or (get("title", "") or "").strip()


def key_of(finding: Finding) -> str:
    if not finding.name_key:
        finding.name_key = name_key(signal_name(finding))
    return finding.name_key


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _last_seen(finding: Finding) -> datetime | None:
    return _aware(finding.last_seen_at) or _aware(finding.created_at)


def _merge_area(keep: Finding, area: str) -> None:
    area = (area or "").strip()
    current = (keep.therapeutic_area or "").strip()
    if not area or area.lower() in current.lower():
        return
    merged = f"{current}; {area}" if current else area
    if len(merged) <= _AREA_MAX:
        keep.therapeutic_area = merged


def register_repeat(keep: Finding, *, seen_at: datetime | None = None, area: str = "", times: int = 1) -> None:
    """Anota en la primera captura que la senal se volvio a ver (`times=0`: misma corrida)."""
    seen_at = _aware(seen_at) or datetime.now(timezone.utc)
    previous = _last_seen(keep)
    if previous is None or seen_at > previous:
        keep.last_seen_at = seen_at
    keep.capture_count = (keep.capture_count or 1) + max(times, 0)
    _merge_area(keep, area)


def removal_blocker(db: Session, finding: Finding) -> str:
    """Motivo por el que la senal no se puede borrar, o "" si se puede."""
    tech = db.query(Technology).filter(Technology.finding_id == finding.id).first()
    if tech is None:
        return ""
    in_cycle = (
        db.query(func.count(CycleTechnology.id)).filter(CycleTechnology.technology_id == tech.id).scalar() or 0
    )
    if in_cycle or tech.status != "capturada_no_asignada" or tech.merged_into_id:
        return (
            "La señal ya originó una tecnología asignada a un ciclo: forma parte del "
            "expediente y no se elimina. Márquela como descartada."
        )
    absorbed = db.query(func.count(Technology.id)).filter(Technology.merged_into_id == tech.id).scalar() or 0
    if absorbed:
        return "Otra tecnología se fusionó en esta; no se puede eliminar. Márquela como descartada."
    return ""


def remove_finding(db: Session, finding: Finding) -> None:
    """Borra una senal y su tecnologia de bandeja. Lanza `FindingLocked` si no se puede."""
    blocker = removal_blocker(db, finding)
    if blocker:
        raise FindingLocked(blocker)
    tech = db.query(Technology).filter(Technology.finding_id == finding.id).first()
    db.query(RawRecord).filter(RawRecord.finding_id == finding.id).update(
        {RawRecord.finding_id: None, RawRecord.technology_id: None}, synchronize_session=False
    )
    db.query(Note).filter(Note.entity_type == "finding", Note.entity_id == finding.id).delete(
        synchronize_session=False
    )
    if tech is not None:
        db.query(MergeProposal).filter(
            (MergeProposal.technology_a_id == tech.id) | (MergeProposal.technology_b_id == tech.id)
        ).delete(synchronize_session=False)
        db.delete(tech)
    db.delete(finding)


# Autores de la bitacora que no son una persona del equipo.
_SYSTEM_ACTORS = {"", "sistema", "cli"}
# Procesos masivos que una persona lanza, pero cuyos cambios hace el sistema.
_AUTOMATIC_PATHS = ("/api/scan", "/api/ingest", "/api/config", "/api/sources", "/api/findings/links")
_ID_BATCH = 500


def _batches(values) -> list[list]:
    items = sorted(values)
    return [items[i : i + _ID_BATCH] for i in range(0, len(items), _ID_BATCH)]


def _audit_trail(db: Session, entity_type: str, ids) -> tuple[set[int], set[int]]:
    """De la bitacora: `(ids editados por una persona, ids con su alta registrada)`.

    SQLite puede reutilizar el id de una fila borrada: cada alta reinicia la
    cuenta para no heredar las ediciones de la senal anterior. Un alta hecha a
    mano desde la pantalla tambien es trabajo del equipo.
    """
    edited: set[int] = set()
    created: set[int] = set()
    for chunk in _batches(ids):
        rows = (
            db.query(AuditLog.entity_id, AuditLog.action, AuditLog.user_email, AuditLog.request_path)
            .filter(AuditLog.entity_type == entity_type, AuditLog.entity_id.in_([str(i) for i in chunk]))
            .order_by(AuditLog.id)
            .all()
        )
        for entity_id, action, email, path in rows:
            item = int(entity_id)
            if action == "create":
                edited.discard(item)
                created.add(item)
            by_person = (email or "") not in _SYSTEM_ACTORS and not (path or "").startswith(_AUTOMATIC_PATHS)
            # Pedir una sugerencia no cambia la senal; las demas acciones si son decisiones.
            if by_person and action != "intelligence:suggest":
                edited.add(item)
    return edited, created


def worked_ids(db: Session, findings: list[Finding]) -> set[int]:
    """Senales con trabajo del equipo: no se borran al consolidar.

    La captura llena sola la tipologia y la condicion
    (`sync_technology_from_finding`), asi que tenerlas no prueba que alguien haya
    clasificado: casi ninguna repetida se juntaria. Lo que cuenta es quien las
    puso, segun la bitacora. Sin el alta en la bitacora no se puede saber y se
    asume que fue el equipo. El cluster nunca lo asigna la captura (solo lo
    sugiere): tenerlo siempre es trabajo del equipo.
    """
    ids = {f.id for f in findings}
    worked = {f.id for f in findings if (f.status or "nuevo") != "nuevo"}
    if not ids:
        return worked
    worked |= _audit_trail(db, "findings", ids)[0]
    techs: list[Technology] = []
    for chunk in _batches(ids):
        worked |= {
            i for (i,) in db.query(Note.entity_id).filter(Note.entity_type == "finding", Note.entity_id.in_(chunk))
        }
        # El informe se borraria en cascada con la senal.
        worked |= {i for (i,) in db.query(Recommendation.finding_id).filter(Recommendation.finding_id.in_(chunk))}
        techs += db.query(Technology).filter(Technology.finding_id.in_(chunk)).all()
    edited, created = _audit_trail(db, "technologies", {t.id for t in techs})
    # Alguien reviso el par y decidio que son tecnologias distintas.
    for chunk in _batches(t.id for t in techs):
        for pair in db.query(MergeProposal.technology_a_id, MergeProposal.technology_b_id).filter(
            MergeProposal.status == "descartada",
            MergeProposal.technology_a_id.in_(chunk) | MergeProposal.technology_b_id.in_(chunk),
        ):
            edited.update(pair)
    by_id = {f.id: f for f in findings}
    for tech in techs:
        if (
            tech.cluster_id is not None
            or tech.id in edited
            or (tech.id not in created and (tech.tech_type_id is not None or tech.condition))
            or removal_blocker(db, by_id[tech.finding_id])
        ):
            worked.add(tech.finding_id)
    return worked


def _closed_ids(db: Session, ids) -> set[int]:
    """Senales descartadas o ya fusionadas en otra: se dejan, pero no tienen prioridad para absorber."""
    closed: set[int] = set()
    for chunk in _batches(ids):
        closed |= {i for (i,) in db.query(Finding.id).filter(Finding.id.in_(chunk), Finding.status == "descartado")}
        closed |= {
            i
            for (i,) in db.query(Technology.finding_id).filter(
                Technology.finding_id.in_(chunk),
                (Technology.status == "excluida") | Technology.merged_into_id.isnot(None),
            )
        }
    return closed


def consolidate(db: Session, source_ids: list[int]) -> dict:
    """Junta en una sola senal las capturas repetidas de la fuente (y su organizacion).

    Se conserva la copia trabajada por el equipo mas antigua; si ninguna lo esta,
    la primera captura. Una copia descartada o fusionada nunca se borra, pero no
    desplaza a una mas antigua: la senal viva desapareceria de la bandeja.

    Devuelve el indice nombre -> senal que queda, para que la captura en curso no
    vuelva a insertar lo que ya existe, y el conteo de lo que se junto.
    """
    findings = (
        db.query(Finding)
        .filter(Finding.source_id.in_(source_ids))
        .order_by(Finding.created_at.asc(), Finding.id.asc())
        .all()
    )
    # Lo que trajo un conector (API) tiene su propio registro crudo y su propia
    # desduplicacion por identificador externo: no se toca desde aqui.
    from_connector = {
        fid
        for (fid,) in db.query(RawRecord.finding_id)
        .filter(RawRecord.finding_id.in_([f.id for f in findings]))
        .all()
    } if findings else set()
    index: dict[str, Finding] = {}
    groups: dict[str, list[Finding]] = {}
    for finding in findings:
        key = key_of(finding)
        if key:
            groups.setdefault(key, []).append(finding)
    removed = kept_with_work = 0
    repeated = [f for group in groups.values() if len(group) > 1 for f in group]
    worked = worked_ids(db, repeated)
    closed = _closed_ids(db, worked)
    for key, group in groups.items():
        keep = next((f for f in group if f.id in worked and f.id not in closed), group[0])
        index[key] = keep
        for dup in group:
            if dup is keep:
                continue
            if dup.id in from_connector or dup.id in worked:
                kept_with_work += 1
                continue
            register_repeat(
                keep,
                seen_at=_last_seen(dup),
                area=dup.therapeutic_area or "",
                times=dup.capture_count or 1,
            )
            remove_finding(db, dup)
            removed += 1
    if removed:
        db.flush()
    return {"index": index, "removed": removed, "kept_with_work": kept_with_work}
