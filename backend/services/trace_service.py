import csv
import hashlib
import io
import json
import logging
import re
import time
import uuid
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timezone
from threading import RLock

from google.cloud.bigquery import ArrayQueryParameter, ScalarQueryParameter

logger = logging.getLogger(__name__)

CONTACTS_TABLE = "bi-fcom-drmb-sell-in-sbx.sandbox_pzamora.base_contactos_v2"
SENDS_TABLE = "bi-fcom-drmb-sell-in-sbx.crm_sellers.detalle_contactos_historico"
BATCH_SIZE = 1000
NULL_OPTION = "__NULL__"
SEND_COUNTRIES = {"CL_Sellers", "PE_Sellers", "CO_Sellers"}
DEFAULT_SEND_CSV_MAX_BYTES = 10 * 1024 * 1024
SEND_CSV_MIME_TYPES = {"text/csv", "application/vnd.ms-excel", "application/octet-stream"}
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+$")


def normalize_email(value: str) -> str:
    return (value or "").strip().lower()


def parse_send_csv(file_name: str, content_type: str, content: bytes,
                   max_bytes: int = DEFAULT_SEND_CSV_MAX_BYTES) -> dict:
    safe_name = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    if not safe_name or not safe_name.lower().endswith(".csv"):
        raise ValueError("El archivo debe tener extensión .csv.")
    if media_type not in SEND_CSV_MIME_TYPES:
        raise ValueError("El tipo de contenido del archivo no es CSV válido.")
    if not content:
        raise ValueError("El archivo CSV está vacío.")
    if len(content) > max_bytes:
        raise ValueError(f"El archivo supera el límite de {max_bytes // (1024 * 1024)} MB.")
    if b"\x00" in content:
        raise ValueError("El archivo contiene datos binarios; carga un CSV de texto.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("El CSV debe estar codificado en UTF-8.") from exc

    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        columns = [column.strip() for column in next(reader)]
        if not columns or not any(columns):
            raise ValueError("El CSV debe incluir encabezados.")
        if len(set(columns)) != len(columns):
            raise ValueError("El CSV contiene encabezados duplicados.")
        records = []
        for row in reader:
            if not row:
                row = [""] * len(columns)
            if len(row) != len(columns):
                raise ValueError("El CSV contiene filas con distinta cantidad de columnas.")
            records.append(row)
    except (csv.Error, StopIteration) as exc:
        raise ValueError("No se pudo interpretar el CSV o no contiene encabezados.") from exc

    def normalized_header(column: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", column.casefold()).strip()

    candidates = [
        column for column in columns
        if normalized_header(column) in {"email address", "email", "subscriber key"}
    ]
    preferred = next((column for column in candidates if normalized_header(column) == "email address"), None)
    if preferred is None:
        preferred = next((column for column in candidates if normalized_header(column) == "email"), None)
    if preferred is None and candidates:
        preferred = candidates[0]
    return {
        "file_name": safe_name,
        "file_size": len(content),
        "columns": columns,
        "email_column_candidates": candidates,
        "preferred_email_column": preferred,
        "records": records,
    }


def inspect_send_csv(parsed: dict, email_column: str) -> dict:
    if email_column not in parsed["columns"]:
        raise ValueError("Selecciona una columna válida como email.")
    index = parsed["columns"].index(email_column)
    seen = set()
    emails = []
    empty_emails = 0
    invalid_emails = 0
    duplicate_emails = 0
    for row in parsed["records"]:
        email = normalize_email(row[index])
        if not email:
            empty_emails += 1
        elif not EMAIL_RE.fullmatch(email):
            invalid_emails += 1
        else:
            emails.append(email)
            if email in seen:
                duplicate_emails += 1
            seen.add(email)
    return {
        "file_rows": len(parsed["records"]),
        "valid_emails": len(emails),
        "distinct_valid_emails": len(seen),
        "invalid_emails": invalid_emails,
        "empty_emails": empty_emails,
        "duplicate_emails": duplicate_emails,
        "emails": emails,
    }


DATASET_COLUMNS = [
    "src_id", "contacto", "email", "phone", "Pais", "geography", "tipo_seller",
    "tiene_venta_12m", "tiene_catalogo", "estado_sellers_sx", "mc_held_status",
    "desuscritos_mc", "Seller_Delist", "flag_or0_sin_login_3m",
]

SEARCH_COLUMNS = {
    "seller_id": "src_id",
    "rut": "Rut",
    "email": "email",
    "phone": "phone",
    "name": "Nombre",
}

FILTER_COLUMNS = {
    "contact_type": ("contacto", "Tipo de contacto"),
    "has_sales": ("tiene_venta_12m", "Tiene venta"),
    "seller_segment": ("tipo_seller", "Segmento del seller"),
    "has_catalog": ("tiene_catalogo", "Tiene catálogo"),
    "seller_status": ("estado_sellers_sx", "Estado seller"),
    "held": ("mc_held_status", "HELD"),
    "unsubscribed": ("desuscritos_mc", "Desuscrito"),
    "seller_delist": ("Seller_Delist", "Seller delist"),
    "geography": ("geography", "Geografía"),
    "country": ("Pais", "País"),
    "operational_exclusion": ("flag_or0_sin_login_3m", "Exclusión operacional"),
}

FILTER_CATALOGS = {
    "contact_type": [
        "Comercial", "Representante Bodega", "Seller Full Access",
        "Seller Order Access", "Representante legal", "Seller API Access",
        "FSC - Seller Setup", "Seller API Order Access", "Seller Developer",
        "Seller Catalog Access", "Seller API Product Access",
    ],
    "has_sales": [("1", "Sí"), ("0", "No")],
    "seller_segment": ["Autogestionado", "Híbrido", "Cartera asesorada"],
    "has_catalog": [("1", "Sí"), ("0", "No")],
    "seller_status": ["Activo", "Inactivo", "Riesgo", "Nuevo"],
    "unsubscribed": [("activo_mc", "Activo"), ("unsubscribed", "Desuscrito")],
    "seller_delist": ["Seller delist", "Seller OK"],
    "geography": ["National", "International"],
    "country": ["Chile", "Perú", "Colombia"],
    "operational_exclusion": [("EXCLUDE", "Excluir"), ("KEEP", "Mantener")],
}

GLOBAL_AUDIENCE_COLUMNS = [
    "Pais", "Nombre", "Rut", "src_id", "contacto", "email", "phone",
    "tipo_seller", "desuscritos_mc", "mc_held_status",
]
GLOBAL_SOURCE_COLUMNS = list(dict.fromkeys([*GLOBAL_AUDIENCE_COLUMNS, *DATASET_COLUMNS]))
GLOBAL_SOURCE_INDEX = {column: index for index, column in enumerate(GLOBAL_SOURCE_COLUMNS)}
GLOBAL_CHART_DIMENSIONS = {
    "country": "Pais",
    "geography": "geography",
    "seller_segment": "tipo_seller",
    "seller_status": "estado_sellers_sx",
    "contact_type": "contacto",
}
GLOBAL_PAGE_SIZE = 500
GLOBAL_CACHE_TTL_SECONDS = 60
GLOBAL_CACHE_MAX_ENTRIES = 128
GLOBAL_BASE_ROWS_CACHE_TTL_SECONDS = 24 * 60 * 60
_GLOBAL_QUERY_CACHE: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
_GLOBAL_QUERY_CACHE_LOCK = RLock()
_GLOBAL_BASE_ROWS_CACHE: dict[int, tuple[float, object, tuple[tuple, ...]]] = {}
_GLOBAL_BASE_ROWS_LOCK = RLock()


def _global_cache_get(key: tuple) -> dict | None:
    now = time.monotonic()
    with _GLOBAL_QUERY_CACHE_LOCK:
        entry = _GLOBAL_QUERY_CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            del _GLOBAL_QUERY_CACHE[key]
            return None
        _GLOBAL_QUERY_CACHE.move_to_end(key)
        return deepcopy(value)


def _global_cache_set(key: tuple, value: dict) -> None:
    with _GLOBAL_QUERY_CACHE_LOCK:
        _GLOBAL_QUERY_CACHE[key] = (time.monotonic() + GLOBAL_CACHE_TTL_SECONDS, deepcopy(value))
        _GLOBAL_QUERY_CACHE.move_to_end(key)
        while len(_GLOBAL_QUERY_CACHE) > GLOBAL_CACHE_MAX_ENTRIES:
            _GLOBAL_QUERY_CACHE.popitem(last=False)


def _normalize_global_filters(filters: dict) -> dict[str, list[str]]:
    unknown = set(filters) - set(FILTER_COLUMNS)
    if unknown:
        raise ValueError("Se recibió un filtro de Trace no reconocido.")
    normalized = {}
    for key in FILTER_COLUMNS:
        values = filters.get(key) or []
        if len(values) > 100 or any(not isinstance(value, str) or len(value) > 128 for value in values):
            raise ValueError("La selección del filtro de Trace supera el límite permitido.")
        selected = sorted(set(values))
        if selected:
            normalized[key] = selected
    return normalized


def _global_category_sql(key: str, table_alias: str = "") -> str:
    column = FILTER_COLUMNS[key][0]
    reference = f"{table_alias}.{column}" if table_alias else column
    if key == "operational_exclusion":
        return (
            f"CASE WHEN {reference} IS NULL THEN '{NULL_OPTION}' "
            f"WHEN CAST({reference} AS STRING) = '1' THEN 'EXCLUDE' ELSE 'KEEP' END"
        )
    return f"COALESCE(CAST({reference} AS STRING), '{NULL_OPTION}')"


def _global_filter_conditions(filters: dict[str, list[str]], omit_key: str | None = None):
    conditions = []
    params = []
    for key in FILTER_COLUMNS:
        values = filters.get(key) or []
        if key == omit_key or not values:
            continue
        category = _global_category_sql(key)
        parameter_name = f"global_filter_{key}"
        if key == "operational_exclusion":
            conditions.append(f"({category} != 'EXCLUDE' AND {category} IN UNNEST(@{parameter_name}))")
        else:
            conditions.append(f"{category} IN UNNEST(@{parameter_name})")
        params.append(ArrayQueryParameter(parameter_name, "STRING", values))
    return conditions, params


def _global_scope_condition(scope: str):
    if scope == "all":
        return "TRUE", []
    if scope not in {"Chile", "Perú", "Colombia"}:
        raise ValueError("Selecciona un alcance global válido.")
    return "Pais = @global_country", [ScalarQueryParameter("global_country", "STRING", scope)]


def _global_where(scope: str, filters: dict[str, list[str]], omit_key: str | None = None):
    scope_condition, scope_params = _global_scope_condition(scope)
    filter_conditions, filter_params = _global_filter_conditions(filters, omit_key)
    conditions = [scope_condition, *filter_conditions]
    return " AND ".join(f"({condition})" for condition in conditions), scope_params + filter_params


def _global_row_category(key: str, row: tuple) -> str:
    value = row[GLOBAL_SOURCE_INDEX[FILTER_COLUMNS[key][0]]]
    if key == "operational_exclusion":
        if value is None:
            return NULL_OPTION
        return "EXCLUDE" if str(value) == "1" else "KEEP"
    return NULL_OPTION if value is None else str(value)


def _global_row_matches(row: tuple, filters: dict[str, list[str]], omit_key: str | None = None) -> bool:
    for key, values in filters.items():
        if key == omit_key or not values:
            continue
        category = _global_row_category(key, row)
        if (key == "operational_exclusion" and category == "EXCLUDE") or category not in values:
            return False
    return True


def _global_row_has_contact(row: tuple) -> bool:
    return bool(row[GLOBAL_SOURCE_INDEX["email"]] or row[GLOBAL_SOURCE_INDEX["phone"]])


def _global_row_sellers(rows: list[tuple]) -> set:
    seller_index = GLOBAL_SOURCE_INDEX["src_id"]
    return {row[seller_index] for row in rows if row[seller_index] is not None}


def _dedupe_query_params(params: list) -> list:
    return list({parameter.name: parameter for parameter in params}.values())


def parse_trace_input(raw_input: str, search_type: str = "seller_id") -> dict:
    separator = r"[,;\n\r\t]+" if search_type == "name" else r"[,;\s]+"
    received = [value for value in re.split(separator, raw_input or "") if value]
    if search_type == "name":
        received = [_normalized_name(value) for value in received]
    unique = list(dict.fromkeys(received))
    return {
        "received": len(received),
        "valid_unique": len(unique),
        "invalid": [],
        "duplicates": len(received) - len(unique),
        "identifiers": unique,
    }


def _normalized_name(value: str) -> str:
    return " ".join((value or "").split())


def _row_category(key: str, row: dict) -> str:
    column = FILTER_COLUMNS[key][0]
    value = row.get(column)
    if key == "operational_exclusion":
        if value is None:
            return NULL_OPTION
        return "EXCLUDE" if str(value) == "1" else "KEEP"
    if value is None:
        return NULL_OPTION
    return str(value)


def _option(value: str, label: str | None = None) -> dict:
    return {"value": value, "label": label or value}


def _aggregate_seller_rollups(rows: list[dict]) -> dict:
    processed = len(rows)
    sent = sum(bool(row.get("has_sent")) for row in rows)
    opened = sum(bool(row.get("has_sent")) and bool(row.get("has_open")) for row in rows)
    clicked = sum(bool(row.get("has_sent")) and bool(row.get("has_click")) for row in rows)
    not_sent = processed - sent
    return {
        "sellers_processed": processed,
        "sellers_sent": sent,
        "sellers_not_sent": not_sent,
        "sellers_with_open": opened,
        "sellers_with_click": clicked,
        "open_rate": opened / sent * 100 if sent else None,
        "click_rate": clicked / sent * 100 if sent else None,
        "ctor": clicked / opened * 100 if opened else None,
        "reconciliation_ok": processed == sent + not_sent,
    }


class TraceService:
    def __init__(self, bq, audit_table_id: str = "", snapshot_table_id: str = "",
                 not_found_alert_threshold: float = 0.20,
                 daily_drop_threshold: float = 0.20,
                 members_table_id: str = "bi-fcom-drmb-sell-in-sbx.crm_sellers.trace_audience_members",
                 reconciliation_table_id: str = "bi-fcom-drmb-sell-in-sbx.crm_sellers.trace_send_reconciliation_history"):
        self.bq = bq
        self.audit_table_id = audit_table_id
        self.snapshot_table_id = snapshot_table_id
        self.not_found_alert_threshold = not_found_alert_threshold
        self.daily_drop_threshold = daily_drop_threshold
        self.members_table_id = members_table_id
        self.reconciliation_table_id = reconciliation_table_id

    @staticmethod
    def _checked_table_id(table_id: str, setting_name: str = "TRACE_AUDIENCE_HISTORY_TABLE") -> str:
        table_id = (table_id or "").strip()
        if not table_id:
            raise ValueError(
                f"Falta configurar {setting_name} en backend/.env; "
                "consulta docs/trace-setup.md antes de exportar."
            )
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", table_id):
            raise ValueError(
                "TRACE_AUDIENCE_HISTORY_TABLE debe tener formato proyecto.dataset.tabla."
            )
        return table_id

    def get_filter_options(self) -> dict:
        options = {}
        for key, values in FILTER_CATALOGS.items():
            options[key] = [_option(NULL_OPTION, "Sin dato")]
            for entry in values:
                value, label = entry if isinstance(entry, tuple) else (entry, entry)
                option = _option(value, label)
                if key == "operational_exclusion" and value == "EXCLUDE":
                    option["disabled"] = True
                    option["label"] = "Excluir (siempre fuera de audiencia)"
                options[key].append(option)

        held_rows = self.bq.query(
            f"SELECT DISTINCT mc_held_status AS value FROM `{CONTACTS_TABLE}` "
            "WHERE mc_held_status IS NOT NULL ORDER BY value",
            timeout_s=30,
        )
        options["held"] = [_option(NULL_OPTION, "Sin dato")]
        options["held"].extend(_option(str(row["value"])) for row in held_rows)
        return options

    def _fetch_contacts(self, identifiers: list[str], search_type: str) -> list[dict]:
        if search_type not in SEARCH_COLUMNS:
            raise ValueError("Tipo de búsqueda no soportado.")
        if not identifiers:
            return []

        search_column = SEARCH_COLUMNS[search_type]
        normalized = search_type == "name"
        expression = (
            r"REGEXP_REPLACE(TRIM(Nombre), r'\s+', ' ')"
            if normalized else f"CAST({search_column} AS STRING)"
        )
        columns = ["src_id", "email", "phone", search_column] + [
            value[0] for value in FILTER_COLUMNS.values()
        ]
        select_columns = ", ".join(dict.fromkeys(columns))
        rows = []
        for offset in range(0, len(identifiers), BATCH_SIZE):
            batch = identifiers[offset:offset + BATCH_SIZE]
            values = [_normalized_name(value) for value in batch] if normalized else batch
            rows.extend(self.bq.query(
                f"SELECT {select_columns} FROM `{CONTACTS_TABLE}` "
                f"WHERE {expression} IN UNNEST(@search_values)",
                params=[ArrayQueryParameter("search_values", "STRING", values)],
                timeout_s=60,
            ))
        return rows

    def _apply_filters(self, rows: list[dict], filters: dict) -> tuple[list[dict], list[dict]]:
        unknown = set(filters) - set(FILTER_COLUMNS)
        if unknown:
            raise ValueError("Se recibió un filtro de Trace no reconocido.")

        current = rows
        stages = []
        for key in FILTER_COLUMNS:
            selected = filters.get(key) or []
            if not selected:
                continue
            if key == "operational_exclusion":
                if "EXCLUDE" in selected:
                    raise ValueError("Los sellers marcados para exclusión operacional no son elegibles.")
            before_sellers = {row.get("src_id") for row in current if row.get("src_id") is not None}
            selected_values = set(selected)
            filtered = [row for row in current if _row_category(key, row) in selected_values]
            after_sellers = {row.get("src_id") for row in filtered if row.get("src_id") is not None}
            if key == "operational_exclusion" or before_sellers != after_sellers or len(current) != len(filtered) or selected:
                stages.append({
                "rule": key,
                "label": FILTER_COLUMNS[key][1],
                "before_sellers": len(before_sellers),
                "remaining_sellers": len(after_sellers),
                "excluded_sellers": len(before_sellers - after_sellers),
                "variation_percent": round(
                    (len(after_sellers) - len(before_sellers)) * 100 / len(before_sellers), 2
                ) if before_sellers else None,
                "before_contacts": len(current),
                "remaining_contacts": len(filtered),
                "excluded_contacts": len(current) - len(filtered),
                })
            current = filtered

        return current, stages

    def dataset(self, raw_input: str, search_type: str) -> dict:
        started = time.monotonic()
        parsed = parse_trace_input(raw_input, search_type)
        identifiers = parsed["identifiers"]
        if not identifiers:
            raise ValueError("Ingresa al menos un identificador válido.")

        rows = self._fetch_contacts(identifiers, search_type)
        search_column = SEARCH_COLUMNS[search_type]
        matched = set()
        for row in rows:
            value = row.get(search_column)
            if value is not None:
                matched.add(_normalized_name(str(value)) if search_type == "name" else str(value))
        requested = set(identifiers)
        not_found = sorted(requested - matched)
        found_count = len(requested & matched)
        logger.info(
            "Trace dataset loaded: ids=%d rows=%d duration_ms=%d",
            len(identifiers), len(rows), (time.monotonic() - started) * 1000,
        )
        return {
            "input": {key: parsed[key] for key in ("received", "valid_unique", "invalid", "duplicates")},
            "search_type": search_type,
            "matching": {
                "found_identifiers": found_count,
                "not_found_identifiers": len(not_found),
                "not_found_values": not_found,
            },
            "input_reconciled": found_count + len(not_found) == parsed["valid_unique"],
            "not_found_alert_threshold": self.not_found_alert_threshold,
            "dataset": {
                "columns": DATASET_COLUMNS,
                "rows": [[row.get(column) for column in DATASET_COLUMNS] for row in rows],
            },
        }

    def _global_base_rows(self) -> tuple[tuple, ...]:
        cache_key = id(self.bq)
        now = time.monotonic()
        with _GLOBAL_BASE_ROWS_LOCK:
            cached = _GLOBAL_BASE_ROWS_CACHE.get(cache_key)
            if cached and cached[1] is self.bq and cached[0] > now:
                return cached[2]

            rows = self.bq.query(
                f"SELECT {', '.join(GLOBAL_SOURCE_COLUMNS)} FROM `{CONTACTS_TABLE}`",
                timeout_s=180,
            )
            base_rows = tuple(
                tuple(row.get(column) for column in GLOBAL_SOURCE_COLUMNS)
                for row in rows
            )
            _GLOBAL_BASE_ROWS_CACHE.clear()
            _GLOBAL_BASE_ROWS_CACHE[cache_key] = (
                time.monotonic() + GLOBAL_BASE_ROWS_CACHE_TTL_SECONDS,
                self.bq,
                base_rows,
            )
            return base_rows

    def global_base_dataset(self) -> dict:
        return {
            "dataset": {
                "columns": GLOBAL_SOURCE_COLUMNS,
                "rows": [list(row) for row in self._global_base_rows()],
            },
        }

    def _global_scope_rows(self, scope: str) -> list[tuple]:
        _global_scope_condition(scope)
        if scope == "all":
            return list(self._global_base_rows())
        country_index = GLOBAL_SOURCE_INDEX["Pais"]
        return [row for row in self._global_base_rows() if row[country_index] == scope]

    @staticmethod
    def _global_charts_from_rows(rows: list[tuple]) -> dict:
        seller_index = GLOBAL_SOURCE_INDEX["src_id"]
        charts = {dimension: {} for dimension in GLOBAL_CHART_DIMENSIONS}
        for row in rows:
            seller = row[seller_index]
            for dimension, column in GLOBAL_CHART_DIMENSIONS.items():
                raw_value = row[GLOBAL_SOURCE_INDEX[column]]
                value = NULL_OPTION if raw_value is None else str(raw_value)
                group = charts[dimension].setdefault(value, [set(), 0])
                if seller is not None:
                    group[0].add(seller)
                group[1] += 1

        result = {dimension: [] for dimension in GLOBAL_CHART_DIMENSIONS}
        for dimension, groups in charts.items():
            items = [
                {"value": value, "sellers": len(sellers), "contacts": contacts}
                for value, (sellers, contacts) in groups.items()
            ]
            total_sellers = sum(item["sellers"] for item in items)
            total_contacts = sum(item["contacts"] for item in items)
            for item in items:
                item["pctSellers"] = item["sellers"] * 100 / total_sellers if total_sellers else 0
                item["pctContacts"] = item["contacts"] * 100 / total_contacts if total_contacts else 0
            result[dimension] = sorted(
                items, key=lambda item: (-item["sellers"], -item["contacts"], item["value"]),
            )
        return result

    @staticmethod
    def _global_facets_from_rows(
        rows: list[tuple], filters: dict[str, list[str]],
    ) -> dict:
        seller_index = GLOBAL_SOURCE_INDEX["src_id"]
        facets = {key: {} for key in FILTER_COLUMNS}
        for key in FILTER_COLUMNS:
            groups = facets[key]
            for row in rows:
                seller = row[seller_index]
                if seller is None or not _global_row_matches(row, filters, omit_key=key):
                    continue
                value = _global_row_category(key, row)
                groups.setdefault(value, set()).add(seller)
            facets[key] = [
                {"value": value, "sellers": len(sellers)}
                for value, sellers in sorted(groups.items())
            ]
        return facets

    def _global_summary_from_rows(
        self, scope_rows: list[tuple], filtered_rows: list[tuple],
        filters: dict[str, list[str]],
    ) -> dict:
        seller_index = GLOBAL_SOURCE_INDEX["src_id"]
        base_sellers = _global_row_sellers(scope_rows)
        base_sellers_with_contact = {
            row[seller_index] for row in scope_rows
            if row[seller_index] is not None and _global_row_has_contact(row)
        }
        seller_counts = Counter(
            row[seller_index] for row in scope_rows if row[seller_index] is not None
        )
        stages = []
        remaining_rows = scope_rows
        active_filters = [(key, FILTER_COLUMNS[key][1]) for key in FILTER_COLUMNS if key in filters]
        for key, label in active_filters:
            before_sellers = _global_row_sellers(remaining_rows)
            before_contacts = len(remaining_rows)
            remaining_rows = [
                row for row in remaining_rows
                if _global_row_matches(row, {key: filters[key]})
            ]
            remaining_sellers = _global_row_sellers(remaining_rows)
            stages.append({
                "rule": key,
                "label": label,
                "before_sellers": len(before_sellers),
                "remaining_sellers": len(remaining_sellers),
                "excluded_sellers": len(before_sellers - remaining_sellers),
                "variation_percent": round(
                    (len(remaining_sellers) - len(before_sellers)) * 100 / len(before_sellers), 2,
                ) if before_sellers else None,
                "before_contacts": before_contacts,
                "remaining_contacts": len(remaining_rows),
                "excluded_contacts": before_contacts - len(remaining_rows),
            })

        eligible_sellers = _global_row_sellers(filtered_rows)
        final_rows = [row for row in filtered_rows if _global_row_has_contact(row)]
        final_sellers_with_contact = _global_row_sellers(final_rows)
        filtered_contacts = len(filtered_rows)
        final_contacts = len(final_rows)
        stages.append({
            "rule": "contact_channel",
            "label": "Sin canal de contacto",
            "before_sellers": len(eligible_sellers),
            "remaining_sellers": len(final_sellers_with_contact),
            "excluded_sellers": len(eligible_sellers - final_sellers_with_contact),
            "variation_percent": round(
                (len(final_sellers_with_contact) - len(eligible_sellers)) * 100 / len(eligible_sellers), 2,
            ) if eligible_sellers else None,
            "before_contacts": filtered_contacts,
            "remaining_contacts": final_contacts,
            "excluded_contacts": filtered_contacts - final_contacts,
        })
        base_sellers_count = len(base_sellers)
        eligible_sellers_count = len(eligible_sellers)
        reconciled = (
            0 <= eligible_sellers_count <= base_sellers_count
            and 0 <= filtered_contacts <= len(scope_rows)
            and 0 <= final_contacts <= filtered_contacts
            and 0 <= len(final_sellers_with_contact) <= eligible_sellers_count
            and 0 <= len(base_sellers_with_contact) <= base_sellers_count
            and all(
                0 <= stage["remaining_sellers"] <= stage["before_sellers"]
                and 0 <= stage["remaining_contacts"] <= stage["before_contacts"]
                for stage in stages
            )
        )
        metrics = {
            "foundSellers": base_sellers_count,
            "baseContacts": len(scope_rows),
            "eligibleSellers": eligible_sellers_count,
            "excludedSellers": base_sellers_count - eligible_sellers_count,
            "filteredContacts": filtered_contacts,
            "finalContacts": final_contacts,
            "sellersWithoutContact": base_sellers_count - len(base_sellers_with_contact),
            "sellersWithMultipleContacts": sum(count > 1 for count in seller_counts.values()),
            "reconciled": reconciled,
        }
        return {
            "metrics": metrics,
            "stages": stages,
            "charts": self._global_charts_from_rows(filtered_rows),
            "facets": self._global_facets_from_rows(scope_rows, filters),
        }

    def global_dataset(self, scope: str, filters: dict, page: int = 1) -> dict:
        normalized_filters = _normalize_global_filters(filters)
        filter_key = tuple(
            (key, tuple(normalized_filters[key]))
            for key in FILTER_COLUMNS if key in normalized_filters
        )
        summary_key = ("global-summary", scope, filter_key)
        summary = _global_cache_get(summary_key)
        page_key = ("global-page", scope, filter_key, page)
        page_rows = _global_cache_get(page_key)
        if summary is None or page_rows is None:
            with ThreadPoolExecutor(max_workers=4) as executor:
                summary_future = (
                    executor.submit(self._global_summary, scope, normalized_filters, executor)
                    if summary is None else None
                )
                page_future = (
                    executor.submit(self._global_page, scope, normalized_filters, page)
                    if page_rows is None else None
                )
                if summary_future:
                    summary = summary_future.result()
                    _global_cache_set(summary_key, summary)
                if page_future:
                    page_rows = page_future.result()
                    _global_cache_set(page_key, page_rows)

        total_rows = summary["metrics"]["filteredContacts"]
        return {
            **summary,
            "scope": scope,
            "columns": GLOBAL_AUDIENCE_COLUMNS,
            "rows": page_rows,
            "pagination": {
                "page": page,
                "page_size": GLOBAL_PAGE_SIZE,
                "total_rows": total_rows,
                "total_sellers": summary["metrics"]["eligibleSellers"],
                "total_pages": (total_rows + GLOBAL_PAGE_SIZE - 1) // GLOBAL_PAGE_SIZE,
            },
        }

    def _global_summary(
        self, scope: str, filters: dict[str, list[str]], executor=None,
    ) -> dict:
        if executor is None:
            with ThreadPoolExecutor(max_workers=3) as query_executor:
                return self._global_summary(scope, filters, query_executor)

        charts_future = executor.submit(self._global_chart_data, scope, filters)
        facets_future = executor.submit(self._global_facets, scope, filters)
        scope_condition, scope_params = _global_scope_condition(scope)
        filter_conditions, filter_params = _global_filter_conditions(filters)
        all_filters = " AND ".join(f"({condition})" for condition in filter_conditions) or "TRUE"
        channel_condition = (
            "(COALESCE(CAST(email AS STRING), '') != '' "
            "OR COALESCE(CAST(phone AS STRING), '') != '')"
        )
        table = f"`{CONTACTS_TABLE}`"
        stage_expressions = []
        active_filters = [(key, FILTER_COLUMNS[key][1]) for key in FILTER_COLUMNS if key in filters]
        previous_conditions = []
        for index, (key, _label) in enumerate(active_filters):
            before = " AND ".join(f"({condition})" for condition in previous_conditions) or "TRUE"
            current, _ = _global_filter_conditions({key: filters[key]})
            previous_conditions.extend(current)
            after = " AND ".join(f"({condition})" for condition in previous_conditions) or "TRUE"
            stage_expressions.extend([
                f"COUNT(DISTINCT IF({before}, src_id, NULL)) AS stage_{index}_before_sellers",
                f"COUNT(DISTINCT IF({after}, src_id, NULL)) AS stage_{index}_remaining_sellers",
                f"COUNTIF({before}) AS stage_{index}_before_contacts",
                f"COUNTIF({after}) AS stage_{index}_remaining_contacts",
            ])

        select_fields = [
            "COUNT(*) AS base_contacts",
            "COUNT(DISTINCT src_id) AS base_sellers",
            f"COUNT(DISTINCT IF({channel_condition}, src_id, NULL)) AS base_sellers_with_contact",
            f"COUNTIF({all_filters}) AS filtered_contacts",
            f"COUNT(DISTINCT IF({all_filters}, src_id, NULL)) AS eligible_sellers",
            f"COUNTIF(({all_filters}) AND {channel_condition}) AS final_contacts",
            f"COUNT(DISTINCT IF(({all_filters}) AND {channel_condition}, src_id, NULL)) AS final_sellers_with_contact",
            "(SELECT COUNT(*) FROM ("
            f"SELECT src_id FROM {table} WHERE ({scope_condition}) AND src_id IS NOT NULL "
            "GROUP BY src_id HAVING COUNT(*) > 1"
            ")) AS sellers_with_multiple_contacts",
            *stage_expressions,
        ]
        metrics_rows = self.bq.query(
            f"SELECT {', '.join(select_fields)} FROM {table} WHERE ({scope_condition})",
            params=_dedupe_query_params(scope_params + filter_params),
            timeout_s=120,
        )
        row = metrics_rows[0] if metrics_rows else {}
        base_sellers = int(row.get("base_sellers") or 0)
        eligible_sellers = int(row.get("eligible_sellers") or 0)
        filtered_contacts = int(row.get("filtered_contacts") or 0)
        final_contacts = int(row.get("final_contacts") or 0)
        stages = []
        for index, (key, label) in enumerate(active_filters):
            before_sellers = int(row.get(f"stage_{index}_before_sellers") or 0)
            remaining_sellers = int(row.get(f"stage_{index}_remaining_sellers") or 0)
            before_contacts = int(row.get(f"stage_{index}_before_contacts") or 0)
            remaining_contacts = int(row.get(f"stage_{index}_remaining_contacts") or 0)
            stages.append({
                "rule": key,
                "label": label,
                "before_sellers": before_sellers,
                "remaining_sellers": remaining_sellers,
                "excluded_sellers": before_sellers - remaining_sellers,
                "variation_percent": round(
                    (remaining_sellers - before_sellers) * 100 / before_sellers, 2
                ) if before_sellers else None,
                "before_contacts": before_contacts,
                "remaining_contacts": remaining_contacts,
                "excluded_contacts": before_contacts - remaining_contacts,
            })
            if index + 1 < len(active_filters):
                next_index = index + 1
                row[f"stage_{next_index}_before_sellers"] = remaining_sellers
                row[f"stage_{next_index}_before_contacts"] = remaining_contacts

        filtered_sellers_with_contact = int(row.get("final_sellers_with_contact") or 0)
        base_contacts = int(row.get("base_contacts") or 0)
        final_sellers_with_contact = filtered_sellers_with_contact
        base_sellers_with_contact = int(row.get("base_sellers_with_contact") or 0)
        reconciled = (
            0 <= eligible_sellers <= base_sellers
            and 0 <= filtered_contacts <= base_contacts
            and 0 <= final_contacts <= filtered_contacts
            and 0 <= final_sellers_with_contact <= eligible_sellers
            and 0 <= base_sellers_with_contact <= base_sellers
            and all(
                0 <= stage["remaining_sellers"] <= stage["before_sellers"]
                and 0 <= stage["remaining_contacts"] <= stage["before_contacts"]
                for stage in stages
            )
        )
        stages.append({
            "rule": "contact_channel",
            "label": "Sin canal de contacto",
            "before_sellers": eligible_sellers,
            "remaining_sellers": filtered_sellers_with_contact,
            "excluded_sellers": eligible_sellers - filtered_sellers_with_contact,
            "variation_percent": round(
                (filtered_sellers_with_contact - eligible_sellers) * 100 / eligible_sellers, 2
            ) if eligible_sellers else None,
            "before_contacts": filtered_contacts,
            "remaining_contacts": final_contacts,
            "excluded_contacts": filtered_contacts - final_contacts,
        })

        charts = charts_future.result()
        facets = facets_future.result()
        metrics = {
            "foundSellers": base_sellers,
            "baseContacts": base_contacts,
            "eligibleSellers": eligible_sellers,
            "excludedSellers": base_sellers - eligible_sellers,
            "filteredContacts": filtered_contacts,
            "finalContacts": final_contacts,
            "sellersWithoutContact": base_sellers - int(row.get("base_sellers_with_contact") or 0),
            "sellersWithMultipleContacts": int(row.get("sellers_with_multiple_contacts") or 0),
            "reconciled": reconciled,
        }
        return {"metrics": metrics, "stages": stages, "charts": charts, "facets": facets}

    def _global_chart_data(self, scope: str, filters: dict[str, list[str]]) -> dict:
        table = f"`{CONTACTS_TABLE}`"
        where, params = _global_where(scope, filters)
        columns = list(GLOBAL_CHART_DIMENSIONS.values())
        dimension_case = "CASE " + " ".join(
            f"WHEN GROUPING({column}) = 0 THEN '{dimension}'"
            for dimension, column in GLOBAL_CHART_DIMENSIONS.items()
        ) + " END"
        value_case = "CASE " + " ".join(
            f"WHEN GROUPING({column}) = 0 THEN COALESCE(CAST({column} AS STRING), '{NULL_OPTION}')"
            for column in columns
        ) + " END"
        grouping_sets = ", ".join(f"({column})" for column in columns)
        rows = self.bq.query(
            f"SELECT {dimension_case} AS dimension, {value_case} AS value, "
            f"COUNT(DISTINCT src_id) AS sellers, COUNT(*) AS contacts FROM {table} "
            f"WHERE {where} GROUP BY GROUPING SETS ({grouping_sets})",
            params=params, timeout_s=120,
        )
        charts = {dimension: [] for dimension in GLOBAL_CHART_DIMENSIONS}
        for item in rows:
            dimension = item["dimension"]
            charts[dimension].append({
                "value": item["value"],
                "sellers": int(item["sellers"] or 0),
                "contacts": int(item["contacts"] or 0),
            })
        for items in charts.values():
            total_sellers = sum(item["sellers"] for item in items)
            total_contacts = sum(item["contacts"] for item in items)
            for item in items:
                item["pctSellers"] = item["sellers"] * 100 / total_sellers if total_sellers else 0
                item["pctContacts"] = item["contacts"] * 100 / total_contacts if total_contacts else 0
            items.sort(key=lambda item: (-item["sellers"], -item["contacts"]))
        return charts

    def _global_facets(self, scope: str, filters: dict[str, list[str]]) -> dict:
        table = f"`{CONTACTS_TABLE}`"
        scope_condition, query_params = _global_scope_condition(scope)
        facet_structs = []
        for key in FILTER_COLUMNS:
            conditions, params = _global_filter_conditions(filters, omit_key=key)
            query_params.extend(params)
            condition = " AND ".join(f"({item})" for item in conditions) or "TRUE"
            facet_structs.append(
                f"STRUCT('{key}' AS dimension, {_global_category_sql(key)} AS value, "
                f"({condition}) AS included)"
            )
        rows = self.bq.query(
            "SELECT facet.dimension, facet.value, COUNT(DISTINCT src_id) AS sellers "
            f"FROM {table} CROSS JOIN UNNEST([{', '.join(facet_structs)}]) AS facet "
            f"WHERE ({scope_condition}) AND src_id IS NOT NULL AND facet.included "
            "GROUP BY facet.dimension, facet.value",
            params=_dedupe_query_params(query_params), timeout_s=120,
        )
        facets = {key: [] for key in FILTER_COLUMNS}
        for item in rows:
            facets[item["dimension"]].append({
                "value": item["value"], "sellers": int(item["sellers"] or 0),
            })
        return facets

    def _global_page(self, scope: str, filters: dict[str, list[str]], page: int) -> list[dict]:
        table = f"`{CONTACTS_TABLE}`"
        where, params = _global_where(scope, filters)
        sort_columns = [
            "Pais", "src_id", "contacto", "email", "phone", "Nombre", "Rut",
            "tipo_seller", "desuscritos_mc", "mc_held_status",
        ]
        query_params = params + [
            ScalarQueryParameter("limit", "INT64", GLOBAL_PAGE_SIZE),
            ScalarQueryParameter("offset", "INT64", (page - 1) * GLOBAL_PAGE_SIZE),
        ]
        return self.bq.query(
            f"SELECT {', '.join(GLOBAL_AUDIENCE_COLUMNS)} FROM {table} "
            f"WHERE {where} ORDER BY {', '.join(sort_columns)} LIMIT @limit OFFSET @offset",
            params=query_params, timeout_s=60,
        )

    def preview(self, raw_input: str, search_type: str, filters: dict,
                _source_rows: list[dict] | None = None) -> dict:
        parsed = parse_trace_input(raw_input, search_type)
        identifiers = parsed["identifiers"]
        if not identifiers:
            raise ValueError("Ingresa al menos un identificador válido.")

        rows = _source_rows if _source_rows is not None else self._fetch_contacts(identifiers, search_type)
        matched_identifiers = set()
        for row in rows:
            source_value = row.get(SEARCH_COLUMNS[search_type])
            if source_value is None:
                continue
            matched = str(source_value)
            if search_type == "name":
                matched = _normalized_name(matched)
            matched_identifiers.add(matched)
        requested = {
            _normalized_name(value) if search_type == "name" else value
            for value in identifiers
        }
        not_found = sorted(requested - matched_identifiers)
        found_sellers = {row.get("src_id") for row in rows if row.get("src_id") is not None}
        contact_counts = Counter(row.get("src_id") for row in rows if row.get("src_id") is not None)

        filtered, stages = self._apply_filters(rows, filters)
        sellers_before_channels = {
            row.get("src_id") for row in filtered if row.get("src_id") is not None
        }
        contacts = [row for row in filtered if row.get("email") or row.get("phone")]
        eligible_sellers = {row.get("src_id") for row in filtered if row.get("src_id") is not None}
        final_sellers = {row.get("src_id") for row in contacts if row.get("src_id") is not None}
        stages.append({
            "rule": "contact_channel",
            "label": "Sin canal de contacto",
            "before_sellers": len(sellers_before_channels),
            "remaining_sellers": len(final_sellers),
            "excluded_sellers": len(sellers_before_channels - final_sellers),
            "variation_percent": round(
                (len(final_sellers) - len(sellers_before_channels)) * 100 / len(sellers_before_channels), 2
            ) if sellers_before_channels else None,
            "before_contacts": len(filtered),
            "remaining_contacts": len(contacts),
            "excluded_contacts": len(filtered) - len(contacts),
        })

        excluded_sellers = sum(
            stage["excluded_sellers"] for stage in stages
            if stage["rule"] != "contact_channel"
        )
        matched_count = len(matched_identifiers & requested)
        input_reconciled = matched_count + len(not_found) == parsed["valid_unique"]
        reconciliation_ok = (
            input_reconciled
            and len(found_sellers) == len(eligible_sellers) + excluded_sellers
        )
        alerts = []
        if not_found:
            alerts.append({
                "code": "IDENTIFIERS_NOT_FOUND",
                "severity": "warning",
                "requires_confirmation": (
                    search_type == "seller_id"
                    and len(not_found) / len(identifiers) > self.not_found_alert_threshold
                ),
                "message": f"{len(not_found)} identificadores no aparecen en la base maestra.",
            })
        selected_filter_nulls = any(
            values and any(_row_category(key, row) == NULL_OPTION for row in rows)
            for key, values in filters.items()
        )
        if selected_filter_nulls:
            alerts.append({
                "code": "FILTER_NULLS_PRESENT",
                "severity": "warning",
                "requires_confirmation": False,
                "message": "Hay registros con valores sin dato en filtros aplicados.",
            })
        if not reconciliation_ok:
            alerts.append({
                "code": "COUNTS_NOT_RECONCILED",
                "severity": "error",
                "requires_confirmation": False,
                "message": "Los conteos de sellers no concilian; no se puede descargar.",
            })
        if not final_sellers:
            alerts.append({
                "code": "EMPTY_AUDIENCE",
                "severity": "error",
                "requires_confirmation": False,
                "message": "La audiencia final no contiene sellers elegibles.",
            })
        if not contacts:
            alerts.append({
                "code": "NO_CONTACTS",
                "severity": "error",
                "requires_confirmation": False,
                "message": "La audiencia final no contiene contactos con email o teléfono.",
            })

        return {
            "input": {key: parsed[key] for key in ("received", "valid_unique", "invalid", "duplicates")},
            "search_type": search_type,
            "matching": {
                "found_identifiers": len(matched_identifiers & requested),
                "not_found_identifiers": len(not_found),
                "not_found_values": not_found,
                "found_sellers": len(found_sellers),
                "contacts": len(rows),
                "sellers_without_contact": len(
                    found_sellers - {
                        row.get("src_id") for row in rows
                        if row.get("src_id") is not None and (row.get("email") or row.get("phone"))
                    }
                ),
                "sellers_with_multiple_contacts": sum(1 for count in contact_counts.values() if count > 1),
            },
            "stages": stages,
            "result": {
                "eligible_sellers": len(eligible_sellers),
                "final_contacts": len(contacts),
            },
            "alerts": alerts,
            "reconciliation_ok": reconciliation_ok,
        }

    def export(self, raw_input: str, search_type: str, filters: dict, template: str,
               confirm_warnings: bool, user_email: str) -> tuple[str, str, dict]:
        if not template.strip():
            raise ValueError("El nombre del template es obligatorio.")
        parsed = parse_trace_input(raw_input, search_type)
        if not parsed["identifiers"]:
            raise ValueError("Ingresa al menos un identificador válido.")
        source_rows = self._fetch_contacts(parsed["identifiers"], search_type)
        preview = self.preview(raw_input, search_type, filters, _source_rows=source_rows)
        if not preview["reconciliation_ok"] or preview["result"]["final_contacts"] == 0:
            raise ValueError("La audiencia no cumple las validaciones para descargar.")
        if any(alert["requires_confirmation"] for alert in preview["alerts"]) and not confirm_warnings:
            raise PermissionError("Confirma explícitamente las advertencias antes de descargar.")
        table_id = self._checked_table_id(self.audit_table_id)
        members_table_id = self._checked_table_id(
            self.members_table_id, setting_name="TRACE_AUDIENCE_MEMBERS_TABLE",
        )

        rows, _ = self._apply_filters(
            source_rows, filters,
        )
        rows = [row for row in rows if row.get("email") or row.get("phone")]
        csv_content, filename = self._record_audience_export(
            rows=rows,
            template=template,
            user_email=user_email,
            search_type=search_type,
            initial_sellers=preview["input"]["valid_unique"],
            found_sellers=preview["matching"]["found_sellers"],
            final_sellers=preview["result"]["eligible_sellers"],
            filters=filters,
            exclusions=preview["stages"],
            warnings=preview["alerts"],
        )
        return csv_content, filename, preview

    def global_export(self, scope: str, filters: dict, template: str,
                      confirm_filters: bool, user_email: str) -> tuple[str, str]:
        if not template.strip():
            raise ValueError("El nombre del template es obligatorio.")
        if not confirm_filters:
            raise PermissionError("Confirma explícitamente los filtros antes de descargar.")

        normalized_filters = _normalize_global_filters(filters)
        scope_rows = self._global_scope_rows(scope)
        filtered_rows = [
            row for row in scope_rows if _global_row_matches(row, normalized_filters)
        ]
        summary = self._global_summary_from_rows(scope_rows, filtered_rows, normalized_filters)
        metrics = summary["metrics"]
        if not metrics["reconciled"] or metrics["finalContacts"] == 0:
            raise ValueError("La audiencia global no cumple las validaciones para descargar.")

        rows = [
            {column: row[index] for index, column in enumerate(GLOBAL_SOURCE_COLUMNS)}
            for row in filtered_rows if _global_row_has_contact(row)
        ]
        rows.sort(key=lambda row: tuple(
            str(row.get(column) or "")
            for column in ("Pais", "src_id", "contacto", "email", "phone", "Nombre", "Rut")
        ))
        if len(rows) != metrics["finalContacts"]:
            raise RuntimeError("Los contactos cambiaron durante la descarga; vuelve a consultar.")

        filters_for_history = {"global_scope": [scope], **normalized_filters}
        return self._record_audience_export(
            rows=rows,
            template=template,
            user_email=user_email,
            search_type="global",
            initial_sellers=metrics["foundSellers"],
            found_sellers=metrics["foundSellers"],
            final_sellers=metrics["eligibleSellers"],
            filters=filters_for_history,
            exclusions=summary["stages"],
            warnings=[],
        )

    def _record_audience_export(self, rows: list[dict], template: str, user_email: str,
                                search_type: str, initial_sellers: int,
                                found_sellers: int, final_sellers: int,
                                filters: dict, exclusions: list, warnings: list) -> tuple[str, str]:
        table_id = self._checked_table_id(self.audit_table_id)
        members_table_id = self._checked_table_id(
            self.members_table_id, setting_name="TRACE_AUDIENCE_MEMBERS_TABLE",
        )
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(["email", "seller_id", "phone"])
        for row in rows:
            writer.writerow([row.get("email") or "", row.get("src_id") or "", row.get("phone") or ""])

        audience_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc)
        filename = f"trace_audience_{created_at:%Y%m%dT%H%M%SZ}_{audience_id[:8]}.csv"
        member_rows = []
        duplicate_counts = Counter()
        for row in rows:
            seller_id = row.get("src_id") or None
            email = row.get("email") or None
            phone = row.get("phone") or None
            identity = (seller_id or "", email or "", phone or "")
            occurrence = duplicate_counts[identity]
            duplicate_counts[identity] += 1
            row_id = hashlib.sha256(
                f"{audience_id}\x1f{identity[0]}\x1f{identity[1]}\x1f{identity[2]}\x1f{occurrence}".encode("utf-8")
            ).hexdigest()
            member_rows.append({
                "audience_id": audience_id,
                "created_at": created_at,
                "created_date": created_at.date(),
                "created_by": user_email,
                "template": template.strip(),
                "seller_id": seller_id,
                "email": email,
                "phone": phone,
                "email_normalized": email.strip().lower() if email else None,
                "row_id": row_id,
            })
        audit = {
            "audience_id": audience_id,
            "created_at": created_at,
            "created_date": created_at.date(),
            "created_by": user_email,
            "template": template.strip(),
            "search_type": search_type,
            "initial_sellers": initial_sellers,
            "found_sellers": found_sellers,
            "final_sellers": final_sellers,
            "final_contacts": len(rows),
            "filters_json": json.dumps(filters, ensure_ascii=False),
            "exclusions_json": json.dumps(exclusions, ensure_ascii=False),
            "warnings_json": json.dumps(warnings, ensure_ascii=False),
            "export_file_name": filename,
            "status": "EXPORTED",
        }
        self.bq.insert_rows_dml(members_table_id, member_rows)
        try:
            self.bq.insert_rows_dml(table_id, [audit])
        except Exception as exc:
            try:
                self.bq.execute_dml(
                    f"DELETE FROM `{members_table_id}` WHERE audience_id = @audience_id",
                    params=[ScalarQueryParameter("audience_id", "STRING", audience_id)],
                )
            except Exception:
                logger.error(
                    "Trace audience snapshot cleanup failed: audience_id=%s", audience_id,
                )
                raise RuntimeError(
                    "No se pudo completar el registro de la audiencia ni limpiar su snapshot."
                ) from exc
            logger.warning(
                "Trace audience audit insert failed; snapshot cleaned: audience_id=%s",
                audience_id,
            )
            raise RuntimeError("No se pudo registrar la audiencia exportada.") from exc
        logger.info(
            "Trace audience export completed: audience_id=%s sellers=%d contacts=%d",
            audience_id, audit["final_sellers"], audit["final_contacts"],
        )
        return buffer.getvalue(), filename

    @staticmethod
    def _send_filters(template: str, seller_id: str | None, status: str | None,
                      countries: list[str] | None = None,
                      date_from: date | str | None = None,
                      date_to: date | str | None = None,
                      job_id: str | None = None) -> tuple[str, list]:
        clauses = ["template = @template"]
        params = [ScalarQueryParameter("template", "STRING", template)]
        if seller_id:
            clauses.append("id_seller = @seller_id")
            params.append(ScalarQueryParameter("seller_id", "STRING", seller_id))
        if status:
            status_map = {"ENVIADO": "Enviado", "NO_ENVIADO": "Not Sent"}
            if status not in status_map:
                raise ValueError("Estado de envío no reconocido.")
            clauses.append("estado_envio = @status")
            params.append(ScalarQueryParameter("status", "STRING", status_map[status]))
        selected_countries = countries or []
        unknown_countries = set(selected_countries) - SEND_COUNTRIES
        if unknown_countries:
            raise ValueError("País de envío no reconocido.")
        if selected_countries:
            clauses.append("pais IN UNNEST(@countries)")
            params.append(ArrayQueryParameter("countries", "STRING", selected_countries))
        if bool(date_from) != bool(date_to):
            raise ValueError(
                "Selecciona ambas fechas para definir el rango. Para consultar un solo día, "
                "usa la misma fecha en Desde y Hasta."
            )
        if date_from and date_to:
            start = date.fromisoformat(date_from) if isinstance(date_from, str) else date_from
            end = date.fromisoformat(date_to) if isinstance(date_to, str) else date_to
            if start > end:
                raise ValueError("La fecha Desde no puede ser posterior a la fecha Hasta.")
            clauses.append("DATE(fecha) BETWEEN @date_from AND @date_to")
            params.extend([
                ScalarQueryParameter("date_from", "DATE", start),
                ScalarQueryParameter("date_to", "DATE", end),
            ])
        if job_id:
            clauses.append("CAST(id_jobenvio AS STRING) = @job_id")
            params.append(ScalarQueryParameter("job_id", "STRING", job_id))
        return " AND ".join(clauses), params

    def sends_summary(self, template: str, seller_id: str | None = None,
                      status: str | None = None, countries: list[str] | None = None,
                      date_from: date | str | None = None,
                      date_to: date | str | None = None,
                      job_id: str | None = None,
                      audience_id: str | None = None) -> dict:
        where, params = self._send_filters(
            template, seller_id, status, countries, date_from, date_to, job_id,
        )
        seller_rows = self.bq.query(
            f"""SELECT
              COUNTIF(estado_envio = 'Enviado') > 0 AS has_sent,
              COUNTIF(open = 'Open') > 0 AS has_open,
              COUNTIF(clic = 'Clic') > 0 AS has_click
            FROM `{SENDS_TABLE}` WHERE {where} AND id_seller IS NOT NULL
            GROUP BY id_seller""",
            params=params,
            timeout_s=60,
        )
        result = _aggregate_seller_rollups(seller_rows)
        quality_rows = self.bq.query(
            f"""SELECT COUNT(*) AS contacts_processed,
              COUNTIF(id_seller IS NULL) AS contacts_without_seller,
              COUNTIF(estado_envio IS NULL OR estado_envio NOT IN ('Enviado', 'Not Sent')) AS unclassified_contacts,
              COUNTIF(estado_envio = 'Enviado') AS contacts_sent,
              COUNTIF(estado_envio = 'Not Sent') AS contacts_not_sent,
              MIN(fecha) AS first_date, MAX(fecha) AS last_date
            FROM `{SENDS_TABLE}` WHERE {where}""",
            params=params,
            timeout_s=60,
        )
        quality = quality_rows[0] if quality_rows else {}
        result.update(quality)
        if not result["reconciliation_ok"] or result["contacts_without_seller"] or result["unclassified_contacts"]:
            logger.warning(
                "Trace send data quality: processed=%d sent=%d not_sent=%d null_seller_contacts=%d unknown_status_contacts=%d",
                result["sellers_processed"], result["sellers_sent"], result["sellers_not_sent"],
                result["contacts_without_seller"], result["unclassified_contacts"],
            )
        jobs_where, jobs_params = self._send_filters(
            template, seller_id, status, countries, date_from, date_to,
        )
        jobs = self.bq.query(
            f"""SELECT CAST(id_jobenvio AS STRING) AS job_id, MIN(DATE(fecha)) AS job_date
            FROM `{SENDS_TABLE}` WHERE {jobs_where} AND id_jobenvio IS NOT NULL
            GROUP BY job_id ORDER BY job_date DESC, job_id""",
            params=jobs_params,
            timeout_s=60,
        )
        causes = self.bq.query(
                        f"""SELECT COALESCE(causa, 'Sin causa') AS cause,
                            COUNT(DISTINCT id_seller) AS sellers, COUNT(*) AS contacts
            FROM `{SENDS_TABLE}`
            WHERE {where} AND estado_envio = 'Not Sent'
                        GROUP BY cause ORDER BY sellers DESC, contacts DESC""",
            params=params,
            timeout_s=60,
        )
        country_rows = self.bq.query(
                        f"""WITH seller_country AS (
                            SELECT pais, id_seller,
                                COUNTIF(estado_envio = 'Enviado') > 0 AS has_sent,
                                COUNTIF(open = 'Open') > 0 AS has_open,
                                COUNTIF(clic = 'Clic') > 0 AS has_click
                            FROM `{SENDS_TABLE}` WHERE {where} AND id_seller IS NOT NULL AND pais IS NOT NULL
                            GROUP BY pais, id_seller
                        )
                        SELECT pais AS country, COUNT(*) AS sellers_processed,
                            COUNTIF(has_sent) AS sellers_sent, COUNTIF(NOT has_sent) AS sellers_not_sent,
                            COUNTIF(has_sent AND has_open) AS sellers_with_open,
                            COUNTIF(has_sent AND has_click) AS sellers_with_click
                        FROM seller_country GROUP BY country ORDER BY country""",
                        params=params,
                        timeout_s=60,
                )
        daily = []
        if date_from and date_to and date_from < date_to:
            daily = self.bq.query(
                                f"""WITH seller_day AS (
                                    SELECT DATE(fecha) AS report_date, id_seller,
                                        COUNTIF(estado_envio = 'Enviado') > 0 AS has_sent,
                                        COUNTIF(open = 'Open') > 0 AS has_open,
                                        COUNTIF(clic = 'Clic') > 0 AS has_click
                                    FROM `{SENDS_TABLE}` WHERE {where} AND id_seller IS NOT NULL
                                    GROUP BY report_date, id_seller
                                )
                                SELECT report_date AS date, COUNT(*) AS sellers_processed,
                                    COUNTIF(has_sent) AS sellers_sent, COUNTIF(NOT has_sent) AS sellers_not_sent,
                                    COUNTIF(has_sent AND has_open) AS sellers_with_open,
                                    COUNTIF(has_sent AND has_click) AS sellers_with_click
                                FROM seller_day GROUP BY date ORDER BY date""",
                                params=params,
                                timeout_s=60,
                        )
        audience_summary = None
        if audience_id:
            audience_summary = self._audience_send_summary(
                template, audience_id, seller_id, countries, date_from, date_to, job_id,
            )
        return {
                "template": template, "summary": result, "jobs": jobs,
                "not_sent_causes": causes, "country_performance": country_rows,
                "daily_performance": daily, "audience_summary": audience_summary,
            }

    def _audience_send_summary(self, template: str, audience_id: str,
                               seller_id: str | None, countries: list[str] | None,
                               date_from: date | str | None, date_to: date | str | None,
                               job_id: str | None) -> dict:
        history_table = self._checked_table_id(self.audit_table_id)
        members_table = self._checked_table_id(
            self.members_table_id, setting_name="TRACE_AUDIENCE_MEMBERS_TABLE",
        )
        audience_rows = self.bq.query(
            f"""SELECT h.audience_id, h.template, h.created_at, h.created_by,
              h.final_sellers, h.final_contacts,
              COUNT(DISTINCT m.seller_id) AS member_sellers,
              COUNT(DISTINCT m.row_id) AS member_contacts
            FROM `{history_table}` AS h
            JOIN `{members_table}` AS m USING (audience_id)
            WHERE h.audience_id = @audience_id
            GROUP BY h.audience_id, h.template, h.created_at, h.created_by,
              h.final_sellers, h.final_contacts""",
            params=[ScalarQueryParameter("audience_id", "STRING", audience_id)],
            timeout_s=60,
        )
        if not audience_rows:
            raise ValueError("La audiencia no existe o no tiene miembros persistidos.")
        audience = audience_rows[0]
        if audience["template"] != template:
            raise ValueError("El template no coincide con la audiencia seleccionada.")

        sent_where, sent_params = self._send_filters(
            template, seller_id, None, countries, date_from, date_to, job_id,
        )
        compare_rows = self.bq.query(
            f"""WITH expected AS (
                SELECT DISTINCT seller_id
                FROM `{members_table}`
                WHERE audience_id = @audience_id AND seller_id IS NOT NULL
                  AND (@seller_id IS NULL OR seller_id = @seller_id)
              ), sent AS (
                                SELECT id_seller AS seller_id,
                                    COUNTIF(estado_envio = 'Enviado') > 0 AS has_sent,
                                    COUNTIF(open = 'Open') > 0 AS has_open,
                                    COUNTIF(clic = 'Clic') > 0 AS has_click
                FROM `{SENDS_TABLE}` WHERE {sent_where}
                                    AND id_seller IS NOT NULL
                                GROUP BY seller_id
              )
              SELECT
                (SELECT COUNT(*) FROM expected) AS expected_sellers,
                                (SELECT COUNTIF(s.has_sent) FROM expected e LEFT JOIN sent s USING (seller_id)) AS sellers_sent_from_audience,
                                (SELECT COUNTIF(s.has_sent AND s.has_open) FROM expected e LEFT JOIN sent s USING (seller_id)) AS sellers_with_open_from_audience,
                                (SELECT COUNTIF(s.has_sent AND s.has_click) FROM expected e LEFT JOIN sent s USING (seller_id)) AS sellers_with_click_from_audience,
                                (SELECT COUNTIF(NOT COALESCE(s.has_sent, FALSE)) FROM expected e LEFT JOIN sent s USING (seller_id)) AS sellers_missing_from_history,
                                (SELECT COUNTIF(s.has_sent) FROM sent s LEFT JOIN expected e USING (seller_id) WHERE e.seller_id IS NULL) AS sellers_sent_outside_audience""",
                        params=[ScalarQueryParameter("audience_id", "STRING", audience_id)]
                        + sent_params
                        + ([] if seller_id else [ScalarQueryParameter("seller_id", "STRING", None)]),
            timeout_s=60,
        )
        matched = compare_rows[0] if compare_rows else {}
        expected = matched.get("expected_sellers", 0)
        return {
            **audience,
            **matched,
            "send_rate": matched.get("sellers_sent_from_audience", 0) / expected if expected else None,
        }

    def search_audiences(self, search: str | None, created_by: str | None,
                         created_from: date | str | None, created_to: date | str | None,
                         page: int, page_size: int, members_only: bool = True) -> dict:
        history_table = self._checked_table_id(self.audit_table_id)
        members_table = self._checked_table_id(
            self.members_table_id, setting_name="TRACE_AUDIENCE_MEMBERS_TABLE",
        )
        clauses = []
        if members_only:
            clauses.append(f"EXISTS (SELECT 1 FROM `{members_table}` AS m WHERE m.audience_id = h.audience_id)")
        params = []
        if search:
            clauses.append("(STRPOS(LOWER(h.audience_id), LOWER(@search)) > 0 OR STRPOS(LOWER(h.template), LOWER(@search)) > 0 OR STRPOS(LOWER(h.created_by), LOWER(@search)) > 0)")
            params.append(ScalarQueryParameter("search", "STRING", search.strip()))
        if created_by:
            clauses.append("LOWER(h.created_by) = LOWER(@created_by)")
            params.append(ScalarQueryParameter("created_by", "STRING", created_by.strip()))
        if created_from:
            clauses.append("h.created_date >= @created_from")
            params.append(ScalarQueryParameter("created_from", "DATE", created_from))
        if created_to:
            clauses.append("h.created_date <= @created_to")
            params.append(ScalarQueryParameter("created_to", "DATE", created_to))
        where = " AND ".join(clauses) if clauses else "TRUE"
        total_rows = self.bq.query(
            f"SELECT COUNT(*) AS total FROM `{history_table}` AS h WHERE {where}",
            params=params,
            timeout_s=60,
        )
        rows = self.bq.query(
            f"""SELECT h.audience_id, h.template, h.created_at, h.created_by,
              h.final_sellers, h.final_contacts,
              COUNT(DISTINCT m.seller_id) AS member_sellers,
                            COUNT(DISTINCT m.row_id) AS member_contacts,
                            COUNT(DISTINCT m.row_id) > 0 AS has_members
            FROM `{history_table}` AS h
                        LEFT JOIN `{members_table}` AS m USING (audience_id)
            WHERE {where}
            GROUP BY h.audience_id, h.template, h.created_at, h.created_by,
              h.final_sellers, h.final_contacts
            ORDER BY h.created_at DESC LIMIT @limit OFFSET @offset""",
            params=params + [
                ScalarQueryParameter("limit", "INT64", page_size),
                ScalarQueryParameter("offset", "INT64", (page - 1) * page_size),
            ],
            timeout_s=60,
        )
        return {"items": rows, "page": page, "page_size": page_size,
                "total": total_rows[0]["total"] if total_rows else 0}

    def _send_alert_tables(self) -> tuple[str, str, str]:
        return (
            self._checked_table_id(self.audit_table_id),
            self._checked_table_id(self.members_table_id, "TRACE_AUDIENCE_MEMBERS_TABLE"),
            self._checked_table_id(self.reconciliation_table_id, "TRACE_SEND_RECONCILIATION_HISTORY_TABLE"),
        )

    def get_send_reconciliation(self, reconciliation_id: str) -> dict | None:
        _, _, reconciliation_table = self._send_alert_tables()
        rows = self.bq.query(
            f"""SELECT reconciliation_id, audience_id, template, uploaded_at, uploaded_by,
              expected_sellers, present_sellers, missing_sellers, seller_coverage_rate,
              expected_contacts, present_contacts, missing_contacts, status
            FROM `{reconciliation_table}`
            WHERE reconciliation_id = @reconciliation_id
            LIMIT 1""",
            params=[ScalarQueryParameter("reconciliation_id", "STRING", reconciliation_id)],
            timeout_s=30,
        )
        return rows[0] if rows else None

    def _send_alert_audience_summary(self, audience_id: str) -> dict:
        history_table, members_table, _ = self._send_alert_tables()
        rows = self.bq.query(
            f"""SELECT h.audience_id, h.template, h.created_at, h.created_by,
              h.final_sellers, h.final_contacts,
              COUNT(DISTINCT m.seller_id) AS member_sellers,
              COUNT(DISTINCT m.row_id) AS member_contacts
            FROM `{history_table}` AS h
            JOIN `{members_table}` AS m USING (audience_id)
            WHERE h.audience_id = @audience_id
            GROUP BY h.audience_id, h.template, h.created_at, h.created_by,
              h.final_sellers, h.final_contacts""",
            params=[ScalarQueryParameter("audience_id", "STRING", audience_id)],
            timeout_s=60,
        )
        if not rows:
            raise ValueError("La audiencia no existe o no tiene miembros persistidos.")
        return rows[0]

    def validate_send_csv(self, audience_id: str, file_name: str, content_type: str,
                          content: bytes, email_column: str | None = None,
                          max_bytes: int = DEFAULT_SEND_CSV_MAX_BYTES) -> dict:
        parsed = parse_send_csv(file_name, content_type, content, max_bytes)
        audience = self._send_alert_audience_summary(audience_id)
        email_summary = inspect_send_csv(parsed, email_column) if email_column else None
        file_hash = hashlib.sha256(content).hexdigest()
        _, _, history_table = self._send_alert_tables()
        previous = self.bq.query(
            f"""SELECT reconciliation_id FROM `{history_table}`
            WHERE audience_id = @audience_id AND file_hash = @file_hash
            ORDER BY uploaded_at DESC LIMIT 1""",
            params=[
                ScalarQueryParameter("audience_id", "STRING", audience_id),
                ScalarQueryParameter("file_hash", "STRING", file_hash),
            ],
            timeout_s=30,
        )
        return {
            "audience": audience,
            "file_name": parsed["file_name"],
            "file_size": parsed["file_size"],
            "file_rows": len(parsed["records"]),
            "columns": parsed["columns"],
            "email_column_candidates": parsed["email_column_candidates"],
            "preferred_email_column": parsed["preferred_email_column"],
            "email_quality": {
                key: value for key, value in (email_summary or {}).items() if key != "emails"
            } if email_summary else None,
            "previous_reconciliation_id": previous[0]["reconciliation_id"] if previous else None,
        }

    def reconcile_send_csv(self, audience_id: str, file_name: str, content_type: str,
                           content: bytes, email_column: str, uploaded_by: str,
                           allow_duplicate: bool = False,
                           max_bytes: int = DEFAULT_SEND_CSV_MAX_BYTES) -> dict:
        parsed = parse_send_csv(file_name, content_type, content, max_bytes)
        email_summary = inspect_send_csv(parsed, email_column)
        audience = self._send_alert_audience_summary(audience_id)
        history_table, members_table, reconciliation_table = self._send_alert_tables()
        file_hash = hashlib.sha256(content).hexdigest()
        previous = self.bq.query(
            f"""SELECT reconciliation_id FROM `{reconciliation_table}`
            WHERE audience_id = @audience_id AND file_hash = @file_hash
            ORDER BY uploaded_at DESC LIMIT 1""",
            params=[
                ScalarQueryParameter("audience_id", "STRING", audience_id),
                ScalarQueryParameter("file_hash", "STRING", file_hash),
            ],
            timeout_s=30,
        )
        if previous and not allow_duplicate:
            raise PermissionError(
                "Este archivo ya fue conciliado para la audiencia. Confirma la repetición para continuar."
            )

        members = self.bq.query(
            f"""SELECT seller_id, email, email_normalized, row_id
            FROM `{members_table}` WHERE audience_id = @audience_id ORDER BY row_id""",
            params=[ScalarQueryParameter("audience_id", "STRING", audience_id)],
            timeout_s=60,
        )
        if not members:
            raise ValueError("La audiencia no existe o no tiene miembros persistidos.")

        uploaded_counts = Counter(email_summary["emails"])
        uploaded_emails = set(uploaded_counts)
        expected_emails = set()
        expected_contacts = []
        members_by_seller = {}
        present_sellers = set()
        for member in members:
            email = normalize_email(member.get("email"))
            valid_email = bool(email and EMAIL_RE.fullmatch(email))
            if valid_email:
                expected_emails.add(email)
            present = valid_email and email in uploaded_emails
            seller_id = member.get("seller_id")
            if seller_id:
                seller_id = str(seller_id)
                members_by_seller.setdefault(seller_id, []).append(present)
                if present:
                    present_sellers.add(seller_id)
            expected_contacts.append({
                "seller_id": seller_id,
                "email": member.get("email"),
                "status": "PRESENT" if present else "MISSING",
                "observation": "Presente en archivo de envío" if present else (
                    "La audiencia no contiene un email válido" if not valid_email
                    else "No presente en archivo de envío"
                ),
            })

        expected_sellers_set = {member.get("seller_id") for member in members if member.get("seller_id")}
        expected_sellers = len(expected_sellers_set)
        present_seller_count = len(present_sellers)
        expected_contact_count = len(expected_contacts)
        present_contact_count = sum(row["status"] == "PRESENT" for row in expected_contacts)
        missing_seller_count = expected_sellers - present_seller_count
        missing_contact_count = expected_contact_count - present_contact_count
        seller_coverage = present_seller_count / expected_sellers if expected_sellers else None
        contact_coverage = present_contact_count / expected_contact_count if expected_contact_count else None
        unexpected = sorted(uploaded_emails - expected_emails)
        duplicate_details = [
            {"seller_id": None, "email": email, "status": "DUPLICATE", "observation": f"{count} apariciones"}
            for email, count in sorted(uploaded_counts.items()) if count > 1
        ]
        column_index = parsed["columns"].index(email_column)
        invalid_details = []
        for row in parsed["records"]:
            raw_email = row[column_index].strip()
            if not raw_email or not EMAIL_RE.fullmatch(normalize_email(raw_email)):
                invalid_details.append({
                    "seller_id": None, "email": raw_email, "status": "INVALID",
                    "observation": "Email vacío" if not raw_email else "Formato de email inválido",
                })
        unexpected_details = [
            {"seller_id": None, "email": email, "status": "UNEXPECTED", "observation": "Email no esperado en la audiencia"}
            for email in unexpected
        ]
        seller_partial = []
        for seller_id, outcomes in members_by_seller.items():
            if any(outcomes) and not all(outcomes):
                seller_partial.append({
                    "seller_id": seller_id,
                    "email": None,
                    "status": "PARTIAL",
                    "observation": "Algunos contactos del seller no aparecen en el archivo",
                })

        def alert_for(label: str, expected: int, missing: int) -> dict | None:
            if not expected or not missing:
                return None
            rate = missing / expected
            critical = rate >= self.not_found_alert_threshold
            return {
                "severity": "critical" if critical else "warning",
                "message": (
                    f"Alerta crítica: el porcentaje de {label} ausentes es igual o superior al "
                    f"{self.not_found_alert_threshold:.0%}."
                    if critical else f"Advertencia: {missing} {label} esperados no aparecen en el archivo."
                ),
                "missing": missing,
                "expected": expected,
                "rate": rate,
            }

        alerts = [alert for alert in (
            alert_for("sellers", expected_sellers, missing_seller_count),
            alert_for("contactos", expected_contact_count, missing_contact_count),
        ) if alert]
        if expected_sellers and not missing_seller_count:
            alerts.append({"severity": "success", "message": "Cobertura completa: todos los sellers esperados aparecen en el archivo."})

        reconciliation_id = str(uuid.uuid4())
        uploaded_at = datetime.now(timezone.utc)
        audit = {
            "reconciliation_id": reconciliation_id,
            "audience_id": audience_id,
            "template": audience["template"],
            "uploaded_at": uploaded_at,
            "uploaded_date": uploaded_at.date(),
            "uploaded_by": uploaded_by,
            "file_name": parsed["file_name"],
            "file_hash": file_hash,
            "email_column": email_column,
            "file_rows": email_summary["file_rows"],
            "valid_emails": email_summary["valid_emails"],
            "invalid_emails": email_summary["invalid_emails"] + email_summary["empty_emails"],
            "duplicate_emails": email_summary["duplicate_emails"],
            "expected_sellers": expected_sellers,
            "present_sellers": present_seller_count,
            "missing_sellers": missing_seller_count,
            "expected_contacts": expected_contact_count,
            "present_contacts": present_contact_count,
            "missing_contacts": missing_contact_count,
            "unexpected_contacts": len(unexpected),
            "seller_coverage_rate": seller_coverage,
            "contact_coverage_rate": contact_coverage,
            "status": "COMPLETED",
        }
        self.bq.insert_rows_dml(reconciliation_table, [audit])
        logger.info(
            "Trace send reconciliation completed: reconciliation_id=%s audience_id=%s file_rows=%d valid=%d invalid=%d",
            reconciliation_id, audience_id, audit["file_rows"], audit["valid_emails"], audit["invalid_emails"],
        )
        return {
            **audit,
            "invalid_emails": email_summary["invalid_emails"],
            "empty_emails": email_summary["empty_emails"],
            "details": {
                "missing": [row for row in expected_contacts if row["status"] == "MISSING"],
                "present": [row for row in expected_contacts if row["status"] == "PRESENT"],
                "unexpected": unexpected_details,
                "duplicates": duplicate_details,
                "invalid": invalid_details,
                "partial_sellers": seller_partial,
            },
            "alerts": alerts,
            "source": "CSV cargado manualmente",
        }

    def search_send_alert_history(self, audience_id: str | None,
                                  page: int, page_size: int) -> dict:
        _, _, history_table = self._send_alert_tables()
        clauses = []
        params = []
        if audience_id:
            clauses.append("audience_id = @audience_id")
            params.append(ScalarQueryParameter("audience_id", "STRING", audience_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        count_rows = self.bq.query(
            f"SELECT COUNT(*) AS total FROM `{history_table}` {where}",
            params=params,
            timeout_s=30,
        )
        rows = self.bq.query(
            f"""SELECT reconciliation_id, audience_id, template, uploaded_at,
              uploaded_by, file_name, file_hash, email_column, file_rows,
              valid_emails, invalid_emails, duplicate_emails,
              expected_sellers, present_sellers, missing_sellers,
              expected_contacts, present_contacts, missing_contacts,
              unexpected_contacts, seller_coverage_rate, contact_coverage_rate, status
            FROM `{history_table}` {where}
            ORDER BY uploaded_at DESC LIMIT @limit OFFSET @offset""",
            params=params + [
                ScalarQueryParameter("limit", "INT64", page_size),
                ScalarQueryParameter("offset", "INT64", (page - 1) * page_size),
            ],
            timeout_s=60,
        )
        return {
            "items": rows,
            "page": page,
            "page_size": page_size,
            "total": count_rows[0]["total"] if count_rows else 0,
        }

    def sends_detail(self, template: str, seller_id: str | None, status: str | None,
                     page: int, page_size: int, countries: list[str] | None = None,
                     date_from: date | str | None = None,
                     date_to: date | str | None = None,
                     job_id: str | None = None) -> dict:
        where, params = self._send_filters(
            template, seller_id, status, countries, date_from, date_to, job_id,
        )
        count_rows = self.bq.query(
            f"SELECT COUNT(*) AS total FROM `{SENDS_TABLE}` WHERE {where}",
            params=params,
            timeout_s=60,
        )
        detail_params = params + [
            ScalarQueryParameter("limit", "INT64", page_size),
            ScalarQueryParameter("offset", "INT64", (page - 1) * page_size),
        ]
        rows = self.bq.query(
                        f"""SELECT CAST(id_jobenvio AS STRING) AS job_id, id_seller, email,
                            template, estado_envio, causa, fecha, open, clic,
              CASE estado_envio
                WHEN 'Enviado' THEN 'ENVIADO'
                WHEN 'Not Sent' THEN 'NO_ENVIADO'
                ELSE 'SIN_CLASIFICAR'
              END AS normalized_status
            FROM `{SENDS_TABLE}` WHERE {where}
            ORDER BY fecha DESC LIMIT @limit OFFSET @offset""",
            params=detail_params,
            timeout_s=60,
        )
        total = count_rows[0]["total"] if count_rows else 0
        return {"items": rows, "page": page, "page_size": page_size, "total": total}

    def sends_export(self, template: str, seller_id: str | None, status: str | None,
                     countries: list[str] | None = None,
                     date_from: date | str | None = None,
                     date_to: date | str | None = None,
                     job_id: str | None = None) -> tuple[str, str]:
        where, params = self._send_filters(
            template, seller_id, status, countries, date_from, date_to, job_id,
        )
        rows = self.bq.query(
            f"""SELECT CAST(id_jobenvio AS STRING) AS job_id, id_seller, email,
              template, estado_envio, causa, fecha, open, clic,
              CASE estado_envio
                WHEN 'Enviado' THEN 'ENVIADO'
                WHEN 'Not Sent' THEN 'NO_ENVIADO'
                ELSE 'SIN_CLASIFICAR'
              END AS normalized_status
            FROM `{SENDS_TABLE}` WHERE {where}
            ORDER BY fecha DESC""",
            params=params,
            timeout_s=120,
        )
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Job ID", "Seller ID", "Email", "Template", "Estado original",
            "Estado", "Causa", "Fecha", "Apertura", "Clic",
        ])
        for row in rows:
            values = [
                row.get("job_id"), row.get("id_seller"), row.get("email"),
                row.get("template"), row.get("estado_envio"),
                row.get("normalized_status"), row.get("causa"), row.get("fecha"),
                row.get("open"), row.get("clic"),
            ]
            writer.writerow([
                f"'{value}" if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
                for value in values
            ])
        return output.getvalue(), f"seguimiento_envios_{date.today().isoformat()}.csv"

    def audience_history(self, template: str | None, created_by: str | None,
                         created_from: str | None, created_to: str | None,
                         page: int, page_size: int) -> dict:
        table_id = self._checked_table_id(self.audit_table_id)
        clauses, params = [], []
        if template:
            clauses.append("template = @template")
            params.append(ScalarQueryParameter("template", "STRING", template))
        if created_by:
            clauses.append("created_by = @created_by")
            params.append(ScalarQueryParameter("created_by", "STRING", created_by))
        if created_from:
            clauses.append("created_date >= @created_from")
            params.append(ScalarQueryParameter("created_from", "DATE", created_from))
        if created_to:
            clauses.append("created_date <= @created_to")
            params.append(ScalarQueryParameter("created_to", "DATE", created_to))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        count_rows = self.bq.query(
            f"SELECT COUNT(*) AS total FROM `{table_id}` {where}",
            params=params,
            timeout_s=60,
        )
        rows = self.bq.query(
            f"""SELECT audience_id, created_at, created_by, template, search_type,
              initial_sellers, found_sellers, final_sellers, final_contacts,
              filters_json, exclusions_json, warnings_json, export_file_name, status
            FROM `{table_id}` {where}
            ORDER BY created_at DESC LIMIT @limit OFFSET @offset""",
            params=params + [
                ScalarQueryParameter("limit", "INT64", page_size),
                ScalarQueryParameter("offset", "INT64", (page - 1) * page_size),
            ],
            timeout_s=60,
        )
        return {
            "items": rows,
            "page": page,
            "page_size": page_size,
            "total": count_rows[0]["total"] if count_rows else 0,
        }

    def daily_volume_status(self) -> dict:
        if not self.snapshot_table_id:
            return {"available": False, "message": "Snapshot diario no configurado."}
        table_id = self._checked_table_id(self.snapshot_table_id)
        rows = self.bq.query(
            f"""SELECT snapshot_date, total_rows, distinct_sellers, total_contacts
            FROM `{table_id}` ORDER BY snapshot_date DESC LIMIT 2""",
            timeout_s=30,
        )
        if not rows:
            return {"available": True, "current": None, "previous": None, "alert": False}
        current = rows[0]
        previous = rows[1] if len(rows) > 1 else None
        alert = False
        if previous:
            for metric in ("distinct_sellers", "total_contacts"):
                prior = previous.get(metric) or 0
                if prior and (prior - (current.get(metric) or 0)) / prior >= self.daily_drop_threshold:
                    alert = True
        return {"available": True, "current": current, "previous": previous, "alert": alert}

    def capture_daily_volume(self) -> dict:
        table_id = self._checked_table_id(self.snapshot_table_id)
        counts = self.bq.query(
            f"""SELECT COUNT(*) AS total_rows,
              COUNT(DISTINCT src_id) AS distinct_sellers,
              COUNTIF(email IS NOT NULL OR phone IS NOT NULL) AS total_contacts
            FROM `{CONTACTS_TABLE}`""",
            timeout_s=120,
        )
        if not counts:
            raise RuntimeError("BigQuery no devolvió el conteo diario de contactos.")
        values = counts[0]
        snapshot_date = datetime.now(timezone.utc).date()
        params = [
            ScalarQueryParameter("snapshot_date", "DATE", snapshot_date),
            ScalarQueryParameter("total_rows", "INT64", values["total_rows"]),
            ScalarQueryParameter("distinct_sellers", "INT64", values["distinct_sellers"]),
            ScalarQueryParameter("total_contacts", "INT64", values["total_contacts"]),
        ]
        self.bq.query(
            f"""MERGE `{table_id}` AS target
            USING (SELECT @snapshot_date AS snapshot_date) AS source
            ON target.snapshot_date = source.snapshot_date
            WHEN MATCHED THEN UPDATE SET
              captured_at = CURRENT_TIMESTAMP(),
              total_rows = @total_rows,
              distinct_sellers = @distinct_sellers,
              total_contacts = @total_contacts
            WHEN NOT MATCHED THEN INSERT
              (snapshot_date, captured_at, total_rows, distinct_sellers, total_contacts)
            VALUES
              (@snapshot_date, CURRENT_TIMESTAMP(), @total_rows, @distinct_sellers, @total_contacts)""",
            params=params,
            timeout_s=60,
        )
        return self.daily_volume_status()