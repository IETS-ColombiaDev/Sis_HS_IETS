"""Reproceso de lo ya capturado desde el crudo, sin volver a la fuente (RF03).

Dos correcciones de mapeo del frente B, ambas idempotentes (correr dos veces deja
la base igual) y auditadas por el listener de la bitacora:

1. **openFDA (`fda`)**: el adaptador tomaba la fecha de la ULTIMA solicitud
   (incluidos suplementos de etiquetado y fechas de sometimiento) como fecha de
   aprobacion FDA. Ahora solo la solicitud original aprobada llena
   `fda_approval_date`; lo demas va a `regulatory_status`. `reprocess_fda` vuelve
   a mapear el payload guardado en `raw_records` y corrige la tecnologia.
   Ademas repara la incoherencia "estado sometido a revision + fecha de
   aprobacion" en tecnologias sin crudo de openFDA que la respalde: la fecha pasa
   al estado del tramite y la aprobacion queda vacia.

3. **Datos de producto (RF-003)**: forma farmaceutica, concentracion, via,
   marca y modelo de lo capturado antes de que existieran esos campos.
   `reprocess_product_details` los toma del crudo de openFDA, de
   `Finding.details` y de las reglas sobre titulo y resumen; solo completa lo
   vacio, nunca pisa lo que confirmo el evaluador.

2. **Pipelines de fabricantes (rastreo HTML)**: el nombre de la tecnologia era la
   fila completa de la tabla ("AMO959 AMO959 Prostate cancer Oncology: ...").
   `reprocess_pipelines` separa la fila (`ingest.pipeline_rows`) en producto,
   DCI, indicacion, fase y mecanismo. La fila original se conserva en
   `Finding.raw_content` ("Fila original del pipeline: ...") y en
   `Technology.raw_payload["pipeline"]["row"]`, de donde se relee en cada corrida.

4. **Ruido de captura (auditoria del Modulo 0, 24-11-2026)**: senales de la bandeja
   que el filtro vigente ya no dejaria entrar (texto de menus, leyendas, parrafos,
   paginas indice, empleos, noticias no tecnologicas), el mismo item repetido por
   varios enlaces de una organizacion y productos de consumo de Health Canada.
   `reprocess_noise` las pasa a Descartadas (estado `excluida` con `staging:discard`
   en la bitacora), de donde se pueden restaurar. No borra nada. No se incluye en
   `target=all`: se pide de forma expresa con `target=ruido`.

Uso (en backend/):
    python -m app.reprocess_service                 # simulacion, no escribe
    python -m app.reprocess_service --apply         # aplica ambas correcciones
    python -m app.reprocess_service --apply --only fda
    python -m app.reprocess_service --apply --only producto
O desde la API: POST /api/ingest/reprocess?target=all&apply=true (superadmin).
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date

from sqlalchemy.orm import Session

from . import discard_rules, product_details
from .audit import record_action
from .ingest.fda import FdaConnector
from .ingest.pipeline_rows import ROW_PREFIX, apply_pipeline_fields, is_pipeline_source, parse_row
from .models import Finding, RawRecord, Source, Technology

IN_PROCESS_TOKENS = ("sometid", "submitted", "under review", "en revision", "tramite")
APPROVED_TOKENS = ("aprobad", "approved", "autorizad")


def _dataset_for(payload: dict) -> str:
    if "k_number" in payload:
        return "device/510k"
    if "pma_number" in payload:
        return "device/pma"
    return "drug/drugsfda"


def _tech_for_raw(db: Session, raw: RawRecord) -> Technology | None:
    if raw.technology_id:
        tech = db.get(Technology, raw.technology_id)
        if tech is not None:
            return tech
    if raw.finding_id:
        return db.query(Technology).filter(Technology.finding_id == raw.finding_id).first()
    return None


def reprocess_fda(db: Session, *, apply: bool = False, actor: str = "reproceso") -> dict:
    """Recalcula fecha de aprobacion y estado FDA desde el crudo de openFDA."""
    connector = FdaConnector()
    changes: list[dict] = []
    seen: set[int] = set()
    raws = db.query(RawRecord).filter(RawRecord.connector == "fda").order_by(RawRecord.id).all()
    for raw in raws:
        payload = raw.payload if isinstance(raw.payload, dict) else None
        tech = _tech_for_raw(db, raw)
        if not payload or tech is None or tech.id in seen:
            continue
        seen.add(tech.id)
        record = connector._to_record(payload, _dataset_for(payload))
        if record is None:
            continue
        new_date = record.fda_approval_date
        new_status = record.regulatory_status[:120]
        if tech.fda_approval_date == new_date and (tech.regulatory_status or "") == new_status:
            continue
        changes.append(
            {
                "technology_id": tech.id,
                "motivo": "remapeo_openfda",
                "antes": {"fda_approval_date": _d(tech.fda_approval_date), "regulatory_status": tech.regulatory_status},
                "despues": {"fda_approval_date": _d(new_date), "regulatory_status": new_status},
            }
        )
        if apply:
            tech.fda_approval_date = new_date
            tech.regulatory_status = new_status

    # Incoherencias sin crudo de openFDA que las respalde.
    for tech in db.query(Technology).filter(Technology.fda_approval_date.isnot(None)).all():
        if tech.id in seen:
            continue
        status = (tech.regulatory_status or "").lower()
        if not any(t in status for t in IN_PROCESS_TOKENS) or any(t in status for t in APPROVED_TOKENS):
            continue
        moved = tech.fda_approval_date
        base = re.sub(r"\s*\(\d{4}-\d{2}-\d{2}\)\s*$", "", tech.regulatory_status or "").strip()
        new_status = f"{base} ({_d(moved)})"[:120]
        changes.append(
            {
                "technology_id": tech.id,
                "motivo": "sometido_con_fecha_de_aprobacion",
                "antes": {"fda_approval_date": _d(moved), "regulatory_status": tech.regulatory_status},
                "despues": {"fda_approval_date": None, "regulatory_status": new_status},
            }
        )
        if apply:
            tech.fda_approval_date = None
            tech.regulatory_status = new_status

    return _finish(db, "fda", changes, apply=apply, actor=actor)


def _original_row(finding: Finding | None, tech: Technology) -> str:
    """La fila tal como la entrego la fuente, sin importar cuantas veces se reproceso."""
    stored = ((tech.raw_payload or {}).get("pipeline") or {}).get("row") if isinstance(tech.raw_payload, dict) else None
    if stored:
        return stored
    if finding is not None:
        for line in (finding.raw_content or "").splitlines():
            if line.startswith(ROW_PREFIX):
                return line[len(ROW_PREFIX):]
        return finding.title or ""
    return tech.commercial_name or ""


def reprocess_pipelines(db: Session, *, apply: bool = False, actor: str = "reproceso") -> dict:
    """Separa en campos las filas de pipeline ya capturadas por el rastreo HTML."""
    changes: list[dict] = []
    sources = [s for s in db.query(Source).all() if is_pipeline_source(s)]
    for source in sources:
        for tech in db.query(Technology).filter(Technology.source_id == source.id).order_by(Technology.id).all():
            finding = db.get(Finding, tech.finding_id) if tech.finding_id else None
            row = _original_row(finding, tech)
            parsed = parse_row(row)
            if not parsed:
                continue
            before = {"commercial_name": tech.commercial_name, "indication": tech.indication, "mechanism": tech.mechanism}
            if apply:
                changed = apply_pipeline_fields(finding, tech, row, parsed, source.title)
            else:
                changed = (tech.commercial_name or "") != parsed["name"] or ROW_PREFIX not in ((finding.raw_content if finding else "") or "")
            if changed:
                changes.append(
                    {
                        "technology_id": tech.id,
                        "motivo": "fila_de_pipeline",
                        "antes": before,
                        "despues": {"commercial_name": parsed["name"], "indication": parsed["indication"], "mechanism": parsed["mechanism"]},
                    }
                )
    return _finish(db, "pipeline", changes, apply=apply, actor=actor)


def reprocess_product_details(db: Session, *, apply: bool = False, actor: str = "reproceso") -> dict:
    """Completa los datos de producto de lo ya capturado (solo campos vacios)."""
    connector = FdaConnector()
    from_raw: dict[int, dict] = {}
    for raw in db.query(RawRecord).filter(RawRecord.connector == "fda").order_by(RawRecord.id).all():
        payload = raw.payload if isinstance(raw.payload, dict) else None
        tech = _tech_for_raw(db, raw) if payload else None
        if tech is None or tech.id in from_raw:
            continue
        record = connector._to_record(payload, _dataset_for(payload))
        if record is not None:
            from_raw[tech.id] = record.details

    columns = list(product_details.TECH_COLUMNS.values())
    changes: list[dict] = []
    techs = db.query(Technology).filter(Technology.merged_into_id.is_(None)).order_by(Technology.id).all()
    findings = {f.id: f for f in db.query(Finding).filter(Finding.id.in_([t.finding_id for t in techs if t.finding_id]))}
    for tech in techs:
        finding = findings.get(tech.finding_id)
        details = product_details.merge(
            from_raw.get(tech.id),
            product_details.merge(
                finding.details if finding else None,
                product_details.extract(
                    title=(finding.title if finding else "") or tech.commercial_name,
                    summary=(finding.summary if finding else "") or tech.summary,
                    technology_type=finding.technology_type if finding else "",
                ),
            ),
        )
        before = {c: getattr(tech, c) or "" for c in columns}
        product_details.apply_to_technology(tech, details)
        after = {c: getattr(tech, c) or "" for c in columns}
        if after != before:
            changes.append(
                {
                    "technology_id": tech.id,
                    "motivo": "datos_de_producto",
                    "antes": {k: v for k, v in before.items() if after[k] != v},
                    "despues": {k: v for k, v in after.items() if before[k] != v},
                }
            )
        if not apply:
            for column, value in before.items():
                setattr(tech, column, value)
    return _finish(db, "producto", changes, apply=apply, actor=actor)


NOISE_DISCARD_PREFIX = "Ruido de captura"
STAGING_STATUS = "capturada_no_asignada"
DISCARDED_STATUS = "excluida"
DISCARD_ACTION = "staging:discard"
WEB_CONNECTORS = {"html", "pdf", ""}


def _from_pipeline(finding: Finding | None) -> bool:
    """Fila de una tabla de pipeline: su nombre viene de la celda, no de una frase."""
    from .ingest.pipeline_rows import ROW_PREFIX

    return finding is not None and (finding.raw_content or "").startswith(ROW_PREFIX)


def reprocess_noise(db: Session, *, apply: bool = False, actor: str = "reproceso") -> dict:
    """Retira de la bandeja las senales que el filtro de captura vigente no dejaria entrar.

    Solo toca senales proactivas sin asignar. Usa el mismo criterio que la captura
    (`scraper.capture_noise_reason`), de modo que no descarta nada que hoy entraria.
    """
    from . import scraper
    from .corroboration import org_host
    from .ingest.health_canada import is_consumer_product

    sources = {s.id: s for s in db.query(Source).all()}
    techs = (
        db.query(Technology)
        .filter(
            Technology.status == STAGING_STATUS,
            Technology.source_channel != "reactiva",
            Technology.merged_into_id.is_(None),
        )
        .order_by(Technology.id)
        .all()
    )
    finding_ids = [t.finding_id for t in techs if t.finding_id]
    findings: dict[int, Finding] = {}
    for start in range(0, len(finding_ids), 500):
        chunk = finding_ids[start : start + 500]
        findings.update({x.id: x for x in db.query(Finding).filter(Finding.id.in_(chunk)).all()})

    first_seen: dict[tuple[str, str, str], int] = {}
    changes: list[dict] = []
    for tech in techs:
        source = sources.get(tech.source_id) if tech.source_id else None
        if source is None:
            continue
        finding = findings.get(tech.finding_id) if tech.finding_id else None
        title = ((finding.title if finding is not None else "") or tech.commercial_name or "").strip()
        connector = (source.connector or "html").lower()
        reason = ""
        if connector in WEB_CONNECTORS:
            code = scraper.capture_noise_reason(title)
            if not code and tech.commercial_name and not _from_pipeline(finding):
                # D-03: el nombre que quedo en la bandeja no es un producto ni una molecula.
                code = scraper.name_noise_reason(tech.commercial_name)
            if code:
                reason = scraper.NOISE_LABELS[code]
            else:
                url = ((finding.url if finding is not None else "") or tech.url or "").strip()
                key = (org_host(source.url or ""), title.lower(), url)
                if key[0] and key[1] and key[2]:
                    if first_seen.setdefault(key, tech.id) != tech.id:
                        reason = "Repetida: el mismo ítem ya entró por otro enlace de la misma organización"
        elif connector == "health_canada":
            ingredients = [p.strip() for p in (tech.inn_name or "").split(",") if p.strip()]
            if is_consumer_product(ingredients):
                reason = "Producto de consumo o de venta libre (Health Canada)"
        if not reason:
            continue
        changes.append(
            {"technology_id": tech.id, "motivo": reason, "titulo": title[:200], "fuente": source.title or ""}
        )
        if apply:
            tech.status = DISCARDED_STATUS
            record_action(
                db,
                entity_type="technologies",
                entity_id=tech.id,
                action=DISCARD_ACTION,
                old_value={"status": STAGING_STATUS},
                new_value={"status": DISCARDED_STATUS, "reason": f"{NOISE_DISCARD_PREFIX}: {reason}", "actor": actor},
            )
    return _finish(db, "ruido", changes, apply=apply, actor=actor)


def reprocess_discard_suggestions(db: Session, *, apply: bool = False, actor: str = "reproceso") -> dict:
    """Fecha de aprobacion y descarte sugerido (D-07) de lo que sigue en la bandeja.

    No descarta nada: solo guarda la sugerencia que el equipo confirma o ignora.
    """
    changes: list[dict] = []
    techs = (
        db.query(Technology)
        .filter(Technology.status == STAGING_STATUS, Technology.merged_into_id.is_(None))
        .order_by(Technology.id)
        .all()
    )
    findings = {f.id: f for f in db.query(Finding).filter(Finding.id.in_([t.finding_id for t in techs if t.finding_id]))}
    for tech in techs:
        before = tech.discard_suggestion
        if not discard_rules.apply(tech, findings.get(tech.finding_id)):
            continue
        if tech.discard_suggestion != before:
            changes.append(
                {
                    "technology_id": tech.id,
                    "motivo": "descarte_sugerido",
                    "antes": before,
                    "despues": tech.discard_suggestion,
                }
            )
    return _finish(db, "descarte_sugerido", changes, apply=apply, actor=actor)


def _finish(db: Session, target: str, changes: list[dict], *, apply: bool, actor: str) -> dict:
    if apply and changes:
        record_action(
            db,
            entity_type="technologies",
            entity_id=f"reproceso-{target}",
            action=f"ingest:reprocess_{target}",
            new_value={"cambios": len(changes), "tecnologias": [c["technology_id"] for c in changes][:200], "actor": actor},
        )
        db.commit()
    elif not apply:
        db.rollback()
    return {"target": target, "applied": apply, "changed": len(changes), "changes": changes}


def reprocess_all(db: Session, *, apply: bool = False, only: str = "all", actor: str = "reproceso") -> list[dict]:
    results = []
    if only in ("all", "fda"):
        results.append(reprocess_fda(db, apply=apply, actor=actor))
    if only in ("all", "pipeline"):
        results.append(reprocess_pipelines(db, apply=apply, actor=actor))
    if only in ("all", "producto"):
        results.append(reprocess_product_details(db, apply=apply, actor=actor))
    if only in ("all", "descarte_sugerido"):
        results.append(reprocess_discard_suggestions(db, apply=apply, actor=actor))
    # El ruido no entra en "all": descarta senales y se pide de forma expresa.
    if only == "ruido":
        results.append(reprocess_noise(db, apply=apply, actor=actor))
    return results


def _d(value) -> str | None:
    return value.isoformat() if isinstance(value, date) else (str(value) if value else None)


def main() -> None:  # pragma: no cover - uso manual
    from . import audit
    from .database import SessionLocal

    parser = argparse.ArgumentParser(description="Reprocesa desde el crudo los mapeos corregidos (openFDA y pipelines).")
    parser.add_argument("--apply", action="store_true", help="Escribe los cambios. Sin esta bandera solo simula.")
    parser.add_argument("--only", choices=("all", "fda", "pipeline", "producto", "descarte_sugerido", "ruido"), default="all")
    args = parser.parse_args()
    audit.install_listeners()
    db = SessionLocal()
    try:
        for result in reprocess_all(db, apply=args.apply, only=args.only, actor="cli"):
            print(json.dumps({k: v for k, v in result.items() if k != "changes"}, ensure_ascii=False))
            for change in result["changes"][:50]:
                print("  ", json.dumps(change, ensure_ascii=False, default=str))
    finally:
        db.close()


if __name__ == "__main__":  # pragma: no cover
    main()
