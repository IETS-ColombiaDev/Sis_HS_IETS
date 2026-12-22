"""Adaptador generico de descargas estructuradas (CSV / XLSX).

TGA fue el primer usuario; la EMA y cualquier agencia que publique su listado
como archivo usan lo mismo (D-04). Configuracion en `connector_config`:

- `download_url`: archivo fijo; o bien
- `listing_url` + `latest_link_pattern`: la pagina donde se publica el archivo y
  una expresion regular para sus enlaces. Se toma el mas reciente (fecha en el
  enlace o en su texto; si ninguno la trae, el primero de la pagina). Sirve
  cuando el nombre del archivo cambia cada mes.
- `column_map` (opcional): {campo: [encabezados]}. Sin mapa, las columnas se
  reconocen solas (`table_reader.map_columns`).
- `table` (opcional, si no viene se toma `scan_profile.table` de la fuente):
  `since_days`, `max_rows`, `header_row`, columnas forzadas y filtros.

La descarga va en streaming a un archivo temporal con tope de tamano y con el
User-Agent honesto del escaner; el XLSX se lee en modo `read_only`. La fila de
encabezados se busca sola (la EMA la pone en la fila 9; un archivo exportado
puede traerla en la 15).
"""
from __future__ import annotations

import csv
import io
import re
from urllib.parse import urljoin

from .base import (
    CanonicalRecord,
    Connector,
    ConnectorError,
    ConnectorResult,
    clean_text,
    parse_compact_date,
    register,
    schema_signature,
    stream_bytes,
)

LISTING_MAX_BYTES = 4_000_000


class FileFeedConnector(Connector):
    code = "file_feed"
    label = "Descarga estructurada (CSV / XLSX)"
    description = "Baja un archivo oficial y lo traduce con el mapa de columnas de la fuente."
    min_interval = 1.0
    adapter_version = "2"
    # Cada fila pasa por el filtro de nombres y la desduplicacion por nombre (D-03, D-02).
    name_filter = True

    def fetch(self, *, config: dict, url: str = "") -> ConnectorResult:
        config = config or {}
        if config.get("records"):
            rows = [r for r in config["records"] if isinstance(r, dict)]
            records = [self._to_record(row, config) for row in rows]
            records = [r for r in records if r]
            return ConnectorResult(
                records=records,
                message=f"{len(records)} filas cargadas desde lote local.",
                adapter_version=self.adapter_version,
            )

        endpoint = resolve_file_url(config, url, connector_code=self.code)
        if not endpoint:
            raise ConnectorError(
                "file_feed necesita download_url, listing_url con latest_link_pattern o un lote "
                "en connector_config.records. Para TGA, descargue el CSV/XLSX del ARTG y cárguelo como lote."
            )
        from .. import table_reader

        cfg = table_config(config)
        headers, rows = download_table(endpoint, config, cfg, connector_code=self.code, min_interval=self.min_interval)
        overrides = _column_overrides(config.get("column_map") or {}, headers)
        # Se leen hasta MAX_ROWS_CAP filas; `max_rows` limita las nuevas al guardar (ingest_service).
        items, stats = table_reader.rows_to_items(
            headers, rows, {**cfg, **overrides, "max_rows": table_reader.MAX_ROWS_CAP}, page_url=endpoint
        )
        names = [h or f"col_{i}" for i, h in enumerate(headers)]
        records = []
        for item in items:
            values = rows[item["_row"]] if 0 <= item.get("_row", -1) < len(rows) else []
            row = {names[i]: ("" if v is None else v) for i, v in enumerate(values[: len(names)])}
            record = self._to_record(row, config) if config.get("column_map") else self._from_item(item, row, headers)
            if record:
                records.append(record)
        return ConnectorResult(
            records=records,
            message=(
                f"{len(records)} filas del archivo estructurado (de {stats['rows']}; "
                f"{stats['old']} más antiguas que {cfg['since_days']} días, {stats['repeated']} repetidas, "
                f"{stats['filtered']} fuera de filtro, {stats['cut']} sobre el tope)."
            ),
            schema_signature=schema_signature(table_reader.dict_rows(headers, rows[:3])),
            adapter_version=self.adapter_version,
            endpoint=endpoint,
        )

    def _from_item(self, item: dict, row: dict, headers: list) -> CanonicalRecord | None:
        """Fila reconocida por el lector de tablas (sin mapa de columnas)."""
        from ..signal_dedup import name_key

        name = item["title"]
        when = item.get("_date") or ""
        link = _row_link(row) or item.get("url") or ""
        approval = parse_compact_date(when)
        return CanonicalRecord(
            external_id=(name_key(name) or name)[:180],
            title=name,
            url=clean_text(link, 1000),
            summary=clean_text(item.get("summary") or name, 1500),
            commercial_name=name[:400],
            manufacturer=clean_text(item.get("_manufacturer"), 300),
            indication=clean_text(item.get("_indication") or item.get("therapeutic_area"), 2000),
            therapeutic_area=clean_text(item.get("therapeutic_area"), 300),
            technology_type=clean_text(item.get("technology_type") or "medicamento"),
            development_phase="Registro",
            horizon="inminente" if approval else "transicional",
            regulatory_status="Listado oficial (archivo)",
            published_date=when,
            raw=row or {"fila": item.get("raw_content", "")},
        )

    def _to_record(self, row: dict, config: dict) -> CanonicalRecord | None:
        mapped = _apply_map(row, config.get("column_map") or {})
        external_id = clean_text(mapped.get("external_id") or row.get("id") or "")
        title = clean_text(mapped.get("title") or mapped.get("commercial_name") or "", 590)
        if not external_id and not title:
            return None
        approval = parse_compact_date(str(mapped.get("approval_date") or mapped.get("published_date") or ""))
        return CanonicalRecord(
            external_id=external_id or title[:80],
            title=title or external_id,
            url=clean_text(mapped.get("url") or "", 1000),
            summary=clean_text(mapped.get("summary") or mapped.get("indication") or title, 1500),
            commercial_name=clean_text(mapped.get("commercial_name") or title, 400),
            inn_name=clean_text(mapped.get("inn_name"), 400),
            manufacturer=clean_text(mapped.get("manufacturer"), 300),
            indication=clean_text(mapped.get("indication"), 2000),
            technology_type=clean_text(mapped.get("technology_type") or "medicamento"),
            development_phase=clean_text(mapped.get("development_phase") or "Registro"),
            horizon="inminente" if approval else "transicional",
            fda_approval_date=None,
            ema_approval_date=None,
            regulatory_status=clean_text(mapped.get("regulatory_status") or "Registro TGA / file_feed"),
            published_date=clean_text(mapped.get("published_date")),
            raw=row,
        )


# --------------------------------------------------------------------------- #
#  Configuracion
# --------------------------------------------------------------------------- #
def table_config(config: dict) -> dict:
    from .. import table_reader

    return table_reader.normalize_config(config.get("table"))


def _column_overrides(column_map: dict, headers: list) -> dict:
    """El mapa de columnas del catalogo tambien guia al lector (nombre, fecha, fabricante)."""
    folded = {str(h).strip().lower() for h in headers}
    out: dict = {}
    for target, key in (
        ("title", "name_column"),
        ("commercial_name", "name_column"),
        ("manufacturer", "manufacturer_column"),
        ("indication", "indication_column"),
        ("approval_date", "date_column"),
        ("published_date", "date_column"),
    ):
        if key in out:
            continue
        names = column_map.get(target)
        names = names if isinstance(names, list) else [names] if names else []
        hit = next((n for n in names if str(n).strip().lower() in folded), None)
        if hit:
            out[key] = str(hit)
    return out


def _apply_map(row: dict, column_map: dict) -> dict:
    out: dict[str, str] = {}
    lowered = {str(k).strip().lower(): v for k, v in row.items()}
    for target, candidates in column_map.items():
        names = candidates if isinstance(candidates, list) else [candidates]
        for name in names:
            value = row.get(name)
            if value in (None, ""):
                value = lowered.get(str(name).strip().lower())
            if value not in (None, ""):
                out[target] = value
                break
    for key, value in row.items():
        if key not in out and value not in (None, ""):
            out.setdefault(str(key), value)
    return out


def _row_link(row: dict) -> str:
    for key, value in row.items():
        text = str(value or "").strip()
        if text.lower().startswith(("http://", "https://")) and re.search(r"url|link|enlace", str(key), re.I):
            return text
    return ""


# --------------------------------------------------------------------------- #
#  Archivo mas reciente de una pagina
# --------------------------------------------------------------------------- #
def resolve_file_url(config: dict, url: str = "", *, connector_code: str = "file_feed") -> str:
    """URL del archivo a leer: la fija, o la mas reciente de `listing_url` segun el patron."""
    direct = clean_text(config.get("download_url") or config.get("file_url") or "")
    if direct:
        return direct
    pattern = clean_text(config.get("latest_link_pattern") or "")
    listing = clean_text(config.get("listing_url") or config.get("download_page") or url or "")
    if pattern and listing:
        return latest_link(listing, pattern, connector_code=connector_code)
    return "" if pattern else clean_text(url)


def latest_link(listing_url: str, pattern: str, *, html: str | None = None, connector_code: str = "file_feed") -> str:
    """Enlace mas reciente de la pagina cuyo href (o texto) cumple `pattern`."""
    if html is None:
        spool, content_type, _final = stream_bytes(
            listing_url, max_bytes=LISTING_MAX_BYTES, timeout=60.0, connector_code=connector_code, accept="text/html,*/*"
        )
        with spool:
            html = spool.read().decode("utf-8", errors="replace")
    links = matching_links(html, listing_url, pattern)
    if not links:
        raise ConnectorError(f"No hay enlaces que cumplan «{pattern}» en {listing_url[:160]}.")
    return pick_latest(links)


def matching_links(html: str, base_url: str, pattern: str) -> list[tuple[str, str]]:
    """[(url absoluta, texto del enlace)] en orden de la pagina, sin repetidos."""
    from bs4 import BeautifulSoup

    try:
        regex = re.compile(pattern, re.I)
    except re.error as exc:
        raise ConnectorError(f"latest_link_pattern no es una expresion regular valida: {exc}") from exc
    soup = BeautifulSoup(html or "", "lxml")
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"].strip())
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if href in seen or not (regex.search(href) or regex.search(text)):
            continue
        seen.add(href)
        out.append((href, text))
    return out


_LINK_YM = re.compile(r"(20\d{2})[-_/.]?(0[1-9]|1[0-2])(?:[-_/.]?(0[1-9]|[12]\d|3[01]))?(?!\d)")


def link_date(href: str, text: str = ""):
    """Fecha que declara un enlace (2026-11, 202611, november-2026...), o None."""
    from ..table_reader import parse_date

    for blob in (href, text):
        m = _LINK_YM.search(blob or "")
        if m:
            from datetime import date

            try:
                return date(int(m[1]), int(m[2]), int(m[3] or 1))
            except ValueError:
                pass
        words = re.sub(r"[-_/.]+", " ", (blob or "").rsplit("/", 1)[-1])
        parsed = parse_date(words)
        if parsed:
            return parsed
    return None


def pick_latest(links: list[tuple[str, str]]) -> str:
    dated = [(link_date(href, text), i, href) for i, (href, text) in enumerate(links)]
    with_date = [d for d in dated if d[0]]
    if with_date:
        # La fecha mas nueva; si empatan, la que aparece primero en la pagina.
        return max(with_date, key=lambda d: (d[0], -d[1]))[2]
    return links[0][0]


# --------------------------------------------------------------------------- #
#  Lectura del archivo
# --------------------------------------------------------------------------- #
def download_table(
    endpoint: str, config: dict, cfg: dict, *, connector_code: str = "file_feed", min_interval: float = 0.0
) -> tuple[list, list[list]]:
    """Descarga en streaming y devuelve (encabezados, filas de datos)."""
    spool, content_type, final_url = stream_bytes(endpoint, connector_code=connector_code, min_interval=min_interval)
    with spool:
        return read_table(spool, content_type, config, cfg, name_hint=final_url or endpoint)


def _is_xlsx(fileobj, content_type: str, config: dict, name_hint: str) -> bool:
    fmt = (config.get("format") or "").lower()
    if fmt in ("xlsx", "csv"):
        return fmt == "xlsx"
    hint = (name_hint or config.get("download_url") or config.get("file_url") or "").lower().split("?")[0]
    if "spreadsheet" in (content_type or "") or hint.endswith((".xlsx", ".xlsm")):
        return True
    if hint.endswith(".csv") or "csv" in (content_type or ""):
        return False
    head = fileobj.read(4)
    fileobj.seek(0)
    return head == b"PK\x03\x04"  # un XLSX es un ZIP


def read_table(fileobj, content_type: str, config: dict, cfg: dict, *, name_hint: str = "") -> tuple[list, list[list]]:
    """(encabezados, filas) de un XLSX o CSV ya abierto, con la fila de encabezados detectada.

    Si no se reconoce ningun encabezado, se toma la primera fila (comportamiento anterior).
    """
    from .. import table_reader

    if _is_xlsx(fileobj, content_type, config, name_hint):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - openpyxl esta en requirements
            raise ConnectorError("Para leer XLSX instale openpyxl (ya está en requirements.txt).") from exc
        book = load_workbook(fileobj, read_only=True, data_only=True)
        try:
            sheet_name = config.get("sheet")
            sheet = book[sheet_name] if sheet_name and sheet_name in book.sheetnames else book.active
            return _split(table_reader, sheet.iter_rows(values_only=True), cfg)
        finally:
            book.close()
    text = io.TextIOWrapper(fileobj, encoding="utf-8-sig", errors="replace", newline="")
    try:
        sample = text.read(4096)
        text.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return _split(table_reader, csv.reader(text, dialect), cfg)
    finally:
        text.detach()


def _split(table_reader, rows_iter, cfg: dict) -> tuple[list, list[list]]:
    rows_iter = iter(rows_iter)
    head: list[list] = []
    for row in rows_iter:
        head.append(table_reader.trim_row(row))
        if len(head) >= table_reader.HEADER_SCAN_ROWS:
            break
    index = table_reader.detect_header_row(head, cfg)
    if index < 0:
        index = next((i for i, r in enumerate(head) if any(str(c or "").strip() for c in r)), -1)
    if index < 0:
        return [], []
    headers = [table_reader._cell(h) for h in head[index]]
    width = len(headers)
    body = [r[:width] for r in head[index + 1 :]]
    body.extend(table_reader.trim_row(r)[:width] for r in rows_iter)
    return headers, body


def _parse_tabular(payload: bytes, content_type: str, config: dict) -> list[dict]:
    """Compatibilidad: bytes ya descargados -> filas como diccionarios."""
    from .. import table_reader

    headers, rows = read_table(io.BytesIO(payload), content_type, config, table_reader.normalize_config(config.get("table")))
    return table_reader.dict_rows(headers, rows)


register(FileFeedConnector())
