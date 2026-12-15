import csv
import io
import json
from datetime import date, datetime

import pytest

from backend.services.trace_service import (
    DATASET_COLUMNS, GLOBAL_AUDIENCE_COLUMNS, GLOBAL_SOURCE_COLUMNS,
    GLOBAL_BASE_ROWS_CACHE_TTL_SECONDS, TraceService, _GLOBAL_BASE_ROWS_CACHE,
    _GLOBAL_QUERY_CACHE,
    _aggregate_seller_rollups, _global_category_sql, _global_filter_conditions,
    inspect_send_csv, normalize_email, parse_send_csv, parse_trace_input,
)


class TraceFakeBQ:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.responses = []
        self.response_map = {}
        self.queries = []
        self.inserts = []
        self.dml = []

    def query(self, sql, params=None, timeout_s=None):
        self.queries.append((sql, params or [], timeout_s))
        for marker, response in self.response_map.items():
            if marker in sql:
                return response
        if self.responses:
            return self.responses.pop(0)
        return list(self.rows)

    def insert_rows_dml(self, table_id, rows):
        self.inserts.append((table_id, rows))

    def execute_dml(self, sql, params=None):
        self.dml.append((sql, params or []))
        return 1


def contact(seller, email=None, phone=None, **values):
    return {"src_id": seller, "email": email, "phone": phone, **values}


def test_send_csv_parser_accepts_marketing_cloud_headers_and_counts_email_quality():
    parsed = parse_send_csv(
        "C:\\exports\\mc.csv", "text/csv; charset=utf-8",
        b"Subscriber Key,Email Address\r\nS1, One+tag@example.com \r\nS2,one+tag@example.com\r\nS3,bad\r\nS4,\r\n",
    )

    result = inspect_send_csv(parsed, "Email Address")
    assert parsed["file_name"] == "mc.csv"
    assert parsed["columns"] == ["Subscriber Key", "Email Address"]
    assert parsed["email_column_candidates"] == ["Subscriber Key", "Email Address"]
    assert parsed["preferred_email_column"] == "Email Address"
    assert result["file_rows"] == 4
    assert result["valid_emails"] == 2
    assert result["distinct_valid_emails"] == 1
    assert result["duplicate_emails"] == 1
    assert result["invalid_emails"] == 1
    assert result["empty_emails"] == 1
    assert result["emails"] == ["one+tag@example.com", "one+tag@example.com"]
    assert normalize_email("  A+B@Example.com ") == "a+b@example.com"


def test_send_csv_parser_rejects_bad_extension_mime_size_encoding_and_binary():
    invalid_files = [
        ("mc.xlsx", "text/csv", b"Email Address\na@example.com", 1024),
        ("mc.csv", "application/json", b"Email Address\na@example.com", 1024),
        ("mc.csv", "text/csv", b"Email Address\na@example.com", 4),
        ("mc.csv", "text/csv", b"Email Address\n\xff", 1024),
        ("mc.csv", "text/csv", b"Email Address\n\x00", 1024),
    ]
    for file_name, content_type, content, max_bytes in invalid_files:
        try:
            parse_send_csv(file_name, content_type, content, max_bytes)
        except ValueError:
            pass
        else:
            raise AssertionError("El archivo CSV inválido debía rechazarse")


def test_send_csv_parser_requires_header_and_consistent_column_count():
    for content in [b"", b"\r\n", b"Email,Country\na@example.com"]:
        try:
            parse_send_csv("mc.csv", "text/csv", content)
        except ValueError:
            pass
        else:
            raise AssertionError("El CSV inválido debía rechazarse")


def test_send_alert_reconciliation_conciles_contacts_sellers_and_persists_summary():
    bq = TraceFakeBQ()
    bq.responses = [
        [{"audience_id": "A1", "template": "campaign", "created_by": "creator",
          "member_sellers": 3, "member_contacts": 4, "final_sellers": 3, "final_contacts": 4}],
        [],
        [
            {"seller_id": "S1", "email": "one@example.com", "email_normalized": "one@example.com", "row_id": "r1"},
            {"seller_id": "S1", "email": "two@example.com", "email_normalized": "two@example.com", "row_id": "r2"},
            {"seller_id": "S2", "email": "three@example.com", "email_normalized": "three@example.com", "row_id": "r3"},
            {"seller_id": "S3", "email": None, "email_normalized": None, "row_id": "r4"},
        ],
    ]
    service = TraceService(
        bq, audit_table_id="project.dataset.trace_audience_history",
        reconciliation_table_id="project.dataset.trace_send_reconciliation_history",
    )
    content = (
        b"Email Address\r\none@example.com\r\none@example.com\r\n"
        b"extra@example.com\r\nbad\r\n\r\n"
    )

    result = service.reconcile_send_csv(
        "A1", "mc.csv", "text/csv", content, "Email Address", "operator@example.com",
    )

    assert result["expected_sellers"] == 3
    assert result["present_sellers"] == 1
    assert result["missing_sellers"] == 2
    assert result["expected_contacts"] == 4
    assert result["present_contacts"] == 1
    assert result["missing_contacts"] == 3
    assert result["unexpected_contacts"] == 1
    assert result["valid_emails"] == 3
    assert result["invalid_emails"] == 1
    assert result["empty_emails"] == 1
    assert result["duplicate_emails"] == 1
    assert result["details"]["partial_sellers"][0]["seller_id"] == "S1"
    assert result["details"]["duplicates"][0]["email"] == "one@example.com"
    assert any(alert["severity"] == "critical" for alert in result["alerts"])
    table_id, stored_rows = bq.inserts[0]
    assert table_id == "project.dataset.trace_send_reconciliation_history"
    assert len(stored_rows) == 1
    assert stored_rows[0]["audience_id"] == "A1"
    assert stored_rows[0]["uploaded_by"] == "operator@example.com"
    assert "one@example.com" not in str(stored_rows[0])
    assert "extra@example.com" not in str(stored_rows[0])


def test_send_alert_repeat_upload_requires_confirmation_before_persisting():
    bq = TraceFakeBQ()
    bq.responses = [
        [{"audience_id": "A1", "template": "campaign", "created_by": "creator",
          "member_sellers": 1, "member_contacts": 1, "final_sellers": 1, "final_contacts": 1}],
        [{"reconciliation_id": "R1"}],
    ]
    service = TraceService(
        bq, audit_table_id="project.dataset.trace_audience_history",
        reconciliation_table_id="project.dataset.trace_send_reconciliation_history",
    )

    try:
        service.reconcile_send_csv(
            "A1", "mc.csv", "text/csv", b"Email Address\na@example.com\n",
            "Email Address", "operator@example.com",
        )
    except PermissionError as error:
        assert "Confirma la repetición" in str(error)
    else:
        raise AssertionError("La repetición debía requerir confirmación")
    assert bq.inserts == []


def test_send_alert_validation_returns_quality_metadata_without_email_values():
    bq = TraceFakeBQ()
    bq.responses = [
        [{"audience_id": "A1", "template": "campaign", "member_sellers": 1, "member_contacts": 1}],
        [],
    ]
    service = TraceService(
        bq, audit_table_id="project.dataset.trace_audience_history",
        reconciliation_table_id="project.dataset.trace_send_reconciliation_history",
    )

    result = service.validate_send_csv(
        "A1", "mc.csv", "text/csv", b"Email Address\nprivate@example.com\n", "Email Address",
    )

    assert result["columns"] == ["Email Address"]
    assert result["email_quality"]["valid_emails"] == 1
    assert result["previous_reconciliation_id"] is None
    assert "private@example.com" not in str(result)


def test_get_send_reconciliation_returns_only_summary_fields_from_audit():
    bq = TraceFakeBQ()
    bq.responses = [[{
        "reconciliation_id": "REC-1", "audience_id": "A1", "template": "campaign",
        "expected_sellers": 10, "present_sellers": 8, "missing_sellers": 2,
        "expected_contacts": 12, "present_contacts": 9, "missing_contacts": 3,
        "seller_coverage_rate": 0.8,
    }]]
    service = TraceService(
        bq, audit_table_id="project.dataset.trace_audience_history",
        reconciliation_table_id="project.dataset.trace_send_reconciliation_history",
    )

    result = service.get_send_reconciliation("REC-1")

    assert result["reconciliation_id"] == "REC-1"
    assert result["missing_sellers"] == 2
    assert "missing_seller_ids" not in bq.queries[0][0]
    assert "email" not in bq.queries[0][0].lower()
    assert "FROM `project.dataset.trace_send_reconciliation_history`" in bq.queries[0][0]
    assert bq.queries[0][1][0].value == "REC-1"


def test_history_table_configuration_errors_are_actionable():
    for table_id, message in [
        ("", "Falta configurar TRACE_AUDIENCE_HISTORY_TABLE"),
        ("project.dataset.table/invalid", "debe tener formato proyecto.dataset.tabla"),
    ]:
        try:
            TraceService._checked_table_id(table_id)
        except ValueError as error:
            assert message in str(error)
        else:
            raise AssertionError("La configuración inválida debía rechazarse")


def test_parser_deduplicates_and_preserves_full_names():
    parsed = parse_trace_input("  Ana   María López;\nJuan Pérez ; Ana María López ", "name")

    assert parsed["identifiers"] == ["Ana María López", "Juan Pérez"]
    assert parsed["received"] == 3
    assert parsed["duplicates"] == 1


def test_preview_applies_filters_and_reconciles_missing_ids_and_contacts():
    bq = TraceFakeBQ([
        contact("S1", "one@example.com", None, contacto="Comercial", tiene_venta_12m=1),
        contact("S1", None, "123", contacto="Seller Full Access", tiene_venta_12m=1),
        contact("S2", None, None, contacto="Comercial", tiene_venta_12m=None),
    ])
    service = TraceService(bq)

    result = service.preview("S1 S1 S2 MISSING", "seller_id", {"has_sales": ["1"]})

    assert result["input"] == {
        "received": 4, "valid_unique": 3, "invalid": [], "duplicates": 1,
    }
    assert result["matching"]["found_sellers"] == 2
    assert result["matching"]["not_found_values"] == ["MISSING"]
    assert result["matching"]["sellers_with_multiple_contacts"] == 1
    assert result["matching"]["sellers_without_contact"] == 1
    assert result["result"] == {"eligible_sellers": 1, "final_contacts": 2}
    assert result["reconciliation_ok"] is True
    assert any(alert["code"] == "FILTER_NULLS_PRESENT" for alert in result["alerts"])
    assert any(alert["requires_confirmation"] for alert in result["alerts"])
    assert bq.queries[0][1][0].values == ["S1", "S2", "MISSING"]
    assert "S1" not in bq.queries[0][0]


def test_name_search_is_exact_and_normalizes_whitespace():
    bq = TraceFakeBQ([contact("S1", "one@example.com", Nombre="Ana María López")])
    result = TraceService(bq).preview("Ana   María López", "name", {})

    assert result["matching"]["found_identifiers"] == 1
    assert result["matching"]["not_found_identifiers"] == 0
    assert "REGEXP_REPLACE(TRIM(Nombre), r'\\s+', ' ')" in bq.queries[0][0]


def test_export_writes_exact_csv_header_and_audit_without_identifiers():
    bq = TraceFakeBQ([contact("S1", 'one,quoted@example.com', '123', flag_or0_sin_login_3m=1)])
    service = TraceService(bq, audit_table_id="project.dataset.trace_audience_history")

    output, filename, preview = service.export(
        "S1", "seller_id", {}, "campaign-01", False, "user@example.com",
    )

    rows = list(csv.reader(io.StringIO(output)))
    assert rows[0] == ["email", "seller_id", "phone"]
    assert rows[1] == ["one,quoted@example.com", "S1", "123"]
    assert filename.endswith(".csv")
    assert preview["result"]["final_contacts"] == 1
    table_id, audit_rows = next(
        (table_id, rows) for table_id, rows in bq.inserts
        if table_id == "project.dataset.trace_audience_history"
    )
    assert table_id == "project.dataset.trace_audience_history"
    assert audit_rows[0]["created_by"] == "user@example.com"
    assert audit_rows[0]["template"] == "campaign-01"
    assert isinstance(audit_rows[0]["created_at"], datetime)
    assert isinstance(audit_rows[0]["created_date"], date)
    assert "S1" not in str(audit_rows[0])
    assert "one,quoted@example.com" not in str(audit_rows[0])
    members_table, member_rows = next(
        (table_id, rows) for table_id, rows in bq.inserts
        if table_id == "bi-fcom-drmb-sell-in-sbx.crm_sellers.trace_audience_members"
    )
    assert members_table == "bi-fcom-drmb-sell-in-sbx.crm_sellers.trace_audience_members"
    assert len(member_rows) == 1
    assert member_rows[0]["audience_id"] == audit_rows[0]["audience_id"]
    assert member_rows[0]["email"] == rows[1][0]
    assert member_rows[0]["seller_id"] == rows[1][1]
    assert member_rows[0]["phone"] == rows[1][2]
    assert member_rows[0]["email_normalized"] == "one,quoted@example.com"
    assert member_rows[0]["row_id"]
    assert len(bq.queries) == 1
    assert bq.inserts[1] == ("project.dataset.trace_audience_history", audit_rows)


def test_global_export_reuses_csv_audit_and_member_contract():
    _GLOBAL_BASE_ROWS_CACHE.clear()
    source_rows = []
    for seller, email, phone in [
        ("S1", "one@example.com", "111"), ("S2", None, "222"),
    ]:
        row_data = {column: None for column in GLOBAL_SOURCE_COLUMNS}
        row_data.update({
            "Pais": "Chile", "src_id": seller, "contacto": "Comercial",
            "email": email, "phone": phone, "flag_or0_sin_login_3m": 0,
        })
        source_rows.append(row_data)
    bq = TraceFakeBQ(source_rows)
    service = TraceService(
        bq,
        audit_table_id="project.dataset.trace_audience_history",
        members_table_id="project.dataset.trace_audience_members",
    )
    content, filename = service.global_export(
        "Chile", {"operational_exclusion": ["KEEP"]}, "campaign-global", True,
        "user@example.com",
    )

    rows = list(csv.reader(io.StringIO(content)))
    assert rows == [
        ["email", "seller_id", "phone"],
        ["one@example.com", "S1", "111"],
        ["", "S2", "222"],
    ]
    assert filename.endswith(".csv")
    sql, params, timeout = bq.queries[0]
    assert "flag_or0_sin_login_3m" in sql
    assert params == []
    assert timeout == 180
    assert len(bq.queries) == 1

    member_rows = bq.inserts[0][1]
    audit = bq.inserts[1][1][0]
    assert len(member_rows) == 2
    assert audit["search_type"] == "global"
    assert audit["template"] == "campaign-global"
    assert audit["initial_sellers"] == 2
    assert audit["final_contacts"] == 2
    assert json.loads(audit["filters_json"]) == {
        "global_scope": ["Chile"], "operational_exclusion": ["KEEP"],
    }


def test_global_export_requires_confirmation_before_querying():
    bq = TraceFakeBQ()
    service = TraceService(bq)

    with pytest.raises(PermissionError, match="Confirma explícitamente los filtros"):
        service.global_export("all", {}, "campaign", False, "user@example.com")

    assert bq.queries == []
    assert bq.inserts == []


def test_export_cleans_up_members_when_audience_history_insert_fails():
    class FailingAuditBQ(TraceFakeBQ):
        def insert_rows_dml(self, table_id, rows):
            if table_id.endswith("trace_audience_history"):
                raise RuntimeError("audit unavailable")
            super().insert_rows_dml(table_id, rows)

    bq = FailingAuditBQ()
    service = TraceService(
        bq,
        audit_table_id="project.dataset.trace_audience_history",
        members_table_id="project.dataset.trace_audience_members",
    )
    service._fetch_contacts = lambda identifiers, search_type: [contact("S1", "one@example.com")]
    service.preview = lambda *args, **kwargs: {
        "reconciliation_ok": True,
        "result": {"final_contacts": 1, "eligible_sellers": 1},
        "alerts": [],
        "input": {"valid_unique": 1},
        "matching": {"found_sellers": 1},
        "stages": [],
    }

    with pytest.raises(RuntimeError, match="No se pudo registrar"):
        service.export("S1", "seller_id", {}, "campaign", False, "user@example.com")

    assert len(bq.inserts) == 1
    assert bq.inserts[0][0].endswith("trace_audience_members")
    assert "DELETE FROM `project.dataset.trace_audience_members`" in bq.dml[0][0]
    assert bq.dml[0][1][0].value == bq.inserts[0][1][0]["audience_id"]


def test_audience_send_summary_uses_member_sellers_and_historical_statuses():
        bq = TraceFakeBQ()
        bq.responses = [
                [{"audience_id": "A1", "template": "campaign", "member_sellers": 2,
                    "member_contacts": 3, "final_sellers": 2, "final_contacts": 3}],
                [{"expected_sellers": 2, "sellers_sent_from_audience": 1,
                    "sellers_with_open_from_audience": 1, "sellers_with_click_from_audience": 0,
                    "sellers_missing_from_history": 1, "sellers_sent_outside_audience": 1}],
        ]
        service = TraceService(bq, audit_table_id="project.dataset.trace_audience_history")

        result = service._audience_send_summary("campaign", "A1", None, None, None, None, None)

        assert result["expected_sellers"] == 2
        assert result["sellers_sent_from_audience"] == 1
        assert result["sellers_missing_from_history"] == 1
        assert result["sellers_sent_outside_audience"] == 1
        assert result["send_rate"] == 0.5
        assert bq.queries[0][1][0].value == "A1"
        assert any(param.name == "seller_id" and param.value is None for param in bq.queries[1][1])


def test_search_audiences_is_paginated_and_only_returns_saved_members():
        bq = TraceFakeBQ()
        bq.responses = [[{"total": 1}], [{"audience_id": "A1", "member_sellers": 2}]]

        result = TraceService(
                bq, audit_table_id="project.dataset.trace_audience_history",
        ).search_audiences("campaign", "user@example.com", None, None, 2, 20)

        assert result["total"] == 1
        assert result["page"] == 2
        assert "EXISTS" in bq.queries[0][0]
        assert "LIMIT @limit OFFSET @offset" in bq.queries[1][0]
        assert [param.value for param in bq.queries[0][1]] == ["campaign", "user@example.com"]


def test_search_audiences_can_include_legacy_rows_without_member_snapshots():
    bq = TraceFakeBQ()
    bq.responses = [[{"total": 1}], [{"audience_id": "A1", "has_members": False}]]

    result = TraceService(
        bq, audit_table_id="project.dataset.trace_audience_history",
    ).search_audiences(None, None, None, None, 1, 20, members_only=False)

    assert result["items"][0]["has_members"] is False
    assert "LEFT JOIN" in bq.queries[1][0]
    assert "EXISTS" not in bq.queries[0][0]


def test_download_requires_explicit_confirmation_for_large_missing_share():
    bq = TraceFakeBQ([contact("S1", "one@example.com")])
    service = TraceService(bq, audit_table_id="project.dataset.trace_audience_history")

    try:
        service.export("S1 M1 M2 M3 M4", "seller_id", {}, "campaign", False, "user")
    except PermissionError as error:
        assert "Confirma" in str(error)
    else:
        raise AssertionError("La advertencia de más del 20% debía bloquear la descarga")


def test_unselected_operational_filter_does_not_change_eligibility():
    bq = TraceFakeBQ([
        contact("S1", "one@example.com", flag_or0_sin_login_3m=1),
        contact("S2", "two@example.com", flag_or0_sin_login_3m=None),
        contact("S3", "three@example.com", flag_or0_sin_login_3m=0),
    ])

    service = TraceService(bq)
    result = service.preview("S1 S2 S3", "seller_id", {})

    assert result["result"] == {"eligible_sellers": 3, "final_contacts": 3}
    assert not any(stage["rule"] == "operational_exclusion" for stage in result["stages"])

    filtered = service.preview("S1 S2 S3", "seller_id", {"operational_exclusion": ["KEEP"]})
    assert filtered["result"] == {"eligible_sellers": 1, "final_contacts": 1}
    assert filtered["reconciliation_ok"] is True


def test_sellers_without_contact_channels_remain_eligible():
    bq = TraceFakeBQ([
        contact("S1", "one@example.com"),
        contact("S2"),
    ])

    result = TraceService(bq).preview("S1 S2", "seller_id", {})

    assert result["result"] == {"eligible_sellers": 2, "final_contacts": 1}
    assert result["reconciliation_ok"] is True


def test_send_summary_and_detail_share_parameterized_filters():
    bq = TraceFakeBQ()
    bq.responses = [
                [{"has_sent": True, "has_open": False, "has_click": False}],
                [{"contacts_processed": 1, "contacts_without_seller": 0, "unclassified_contacts": 0,
                    "contacts_sent": 1, "contacts_not_sent": 0, "first_date": date(2026, 11, 1),
                    "last_date": date(2026, 11, 1)}],
                [{"job_id": "J1", "job_date": date(2026, 11, 1)}], [{"cause": "Sin causa", "sellers": 0, "contacts": 0}],
                [], [{"total": 1}], [{"id_seller": "S1"}],
    ]
    service = TraceService(bq)
    template = "t' OR 1=1"

    service.sends_summary(template, "S1", "ENVIADO")
    detail = service.sends_detail(template, "S1", "ENVIADO", 2, 25)

    for sql, params, _ in bq.queries:
        assert template not in sql
        assert "id_seller = @seller_id" in sql
        assert "estado_envio = @status" in sql
        assert [parameter.name for parameter in params[:3]] == ["template", "seller_id", "status"]
        assert [parameter.value for parameter in params[:3]] == [template, "S1", "Enviado"]
    assert detail["total"] == 1
    assert bq.queries[6][1][-2].value == 25
    assert bq.queries[6][1][-1].value == 25


def test_send_filters_parameterize_country_dates_and_job():
    where, params = TraceService._send_filters(
        "summer-campaign", None, None, ["CL_Sellers", "PE_Sellers"],
        "2026-11-01", "2026-11-10", "job-42",
    )

    assert "pais IN UNNEST(@countries)" in where
    assert "DATE(fecha) BETWEEN @date_from AND @date_to" in where
    assert "CAST(id_jobenvio AS STRING) = @job_id" in where
    assert "summer-campaign" not in where
    assert [parameter.name for parameter in params] == [
        "template", "countries", "date_from", "date_to", "job_id",
    ]
    assert params[1].values == ["CL_Sellers", "PE_Sellers"]
    assert params[2].value == date(2026, 11, 1)
    assert params[3].value == date(2026, 11, 10)
    assert params[4].value == "job-42"


def test_send_filters_require_complete_ordered_date_range():
    for date_from, date_to, message in [
        ("2026-11-01", None, "Selecciona ambas fechas"),
        (None, "2026-11-10", "Selecciona ambas fechas"),
        ("2026-11-11", "2026-11-10", "no puede ser posterior"),
    ]:
        try:
            TraceService._send_filters("template", None, None, date_from=date_from, date_to=date_to)
        except ValueError as error:
            assert message in str(error)
        else:
            raise AssertionError("El rango inválido debía rechazarse")


def test_sends_export_includes_all_rows_and_reuses_all_filters():
    bq = TraceFakeBQ()
    bq.responses = [[
        {"job_id": "J1", "id_seller": "S1", "email": "=formula@example.com",
         "template": "campaign", "estado_envio": "Not Sent",
         "normalized_status": "NO_ENVIADO", "causa": "Sin contacto",
         "fecha": date(2026, 11, 1), "open": "Not Open", "clic": "Not Click"},
    ]]

    content, filename = TraceService(bq).sends_export(
        "campaign", "S1", "NO_ENVIADO", ["CL_Sellers"],
        "2026-11-01", "2026-11-10", "J1",
    )

    rows = list(csv.reader(io.StringIO(content)))
    assert rows[0] == [
        "Job ID", "Seller ID", "Email", "Template", "Estado original",
        "Estado", "Causa", "Fecha", "Apertura", "Clic",
    ]
    assert rows[1][0:2] == ["J1", "S1"]
    assert rows[1][2] == "'=formula@example.com"
    assert rows[1][5] == "NO_ENVIADO"
    assert filename.startswith("seguimiento_envios_") and filename.endswith(".csv")
    sql, params, timeout = bq.queries[0]
    assert "ORDER BY fecha DESC" in sql and "LIMIT" not in sql
    assert [parameter.name for parameter in params] == [
        "template", "seller_id", "status", "countries", "date_from", "date_to", "job_id",
    ]
    assert timeout == 120


def test_seller_rollups_are_exclusive_and_interactions_require_sent_status():
    result = _aggregate_seller_rollups([
        {"has_sent": True, "has_open": False, "has_click": False},
        {"has_sent": False, "has_open": True, "has_click": True},
        {"has_sent": True, "has_open": False, "has_click": False},
        {"has_sent": False, "has_open": False, "has_click": False},
        {"has_sent": True, "has_open": True, "has_click": True},
    ])

    assert result["sellers_processed"] == 5
    assert result["sellers_sent"] == 3
    assert result["sellers_not_sent"] == 2
    assert result["sellers_with_open"] == 1
    assert result["sellers_with_click"] == 1
    assert round(result["open_rate"], 2) == 33.33
    assert round(result["click_rate"], 2) == 33.33
    assert result["ctor"] == 100
    assert result["reconciliation_ok"] is True


def test_seller_rollups_return_empty_rates_when_denominators_are_zero():
    result = _aggregate_seller_rollups([])

    assert result["sellers_processed"] == result["sellers_sent"] == result["sellers_not_sent"] == 0
    assert result["open_rate"] is None
    assert result["click_rate"] is None
    assert result["ctor"] is None
    assert result["reconciliation_ok"] is True

def test_dataset_returns_explicit_columns_once_and_reconciles_inputs():
    bq = TraceFakeBQ([contact("S1", "one@example.com", None, contacto="Comercial", Pais="Chile")])

    result = TraceService(bq).dataset("S1 S1 MISSING", "seller_id")

    assert len(bq.queries) == 1
    assert "SELECT *" not in bq.queries[0][0]
    assert result["dataset"]["columns"][0] == "src_id"
    assert result["dataset"]["rows"][0][0] == "S1"
    assert result["matching"]["not_found_values"] == ["MISSING"]
    assert result["input"]["duplicates"] == 1
    assert result["input_reconciled"] is True


def test_global_base_dataset_returns_filter_columns_and_uses_daily_process_cache():
    _GLOBAL_BASE_ROWS_CACHE.clear()
    source_row = {
        column: f"value-{column}" for column in set(DATASET_COLUMNS + ["Nombre", "Rut"])
    }
    bq = TraceFakeBQ([source_row])
    service = TraceService(bq)

    first = service.global_base_dataset()
    second = service.global_base_dataset()

    assert first["dataset"]["columns"] == GLOBAL_SOURCE_COLUMNS
    assert first["dataset"]["rows"] == [[source_row.get(column) for column in GLOBAL_SOURCE_COLUMNS]]
    assert second == first
    assert GLOBAL_BASE_ROWS_CACHE_TTL_SECONDS == 24 * 60 * 60
    assert len(bq.queries) == 1


def test_global_filter_sql_matches_null_multiselect_and_operational_categories():
    assert _global_category_sql("country", "contacts") == (
        "COALESCE(CAST(contacts.Pais AS STRING), '__NULL__')"
    )
    assert _global_category_sql("operational_exclusion") == (
        "CASE WHEN flag_or0_sin_login_3m IS NULL THEN '__NULL__' "
        "WHEN CAST(flag_or0_sin_login_3m AS STRING) = '1' THEN 'EXCLUDE' ELSE 'KEEP' END"
    )

    conditions, params = _global_filter_conditions({
        "country": ["Chile", "__NULL__"],
        "has_sales": ["1", "0"],
        "operational_exclusion": ["KEEP"],
    })

    sql = " AND ".join(conditions)
    assert "COALESCE(CAST(Pais AS STRING), '__NULL__') IN UNNEST(@global_filter_country)" in sql
    assert "COALESCE(CAST(tiene_venta_12m AS STRING), '__NULL__') IN UNNEST(@global_filter_has_sales)" in sql
    assert "CASE WHEN flag_or0_sin_login_3m IS NULL THEN '__NULL__'" in sql
    assert "!= 'EXCLUDE' AND" in sql
    assert {parameter.name: set(parameter.values) for parameter in params} == {
        "global_filter_country": {"Chile", "__NULL__"},
        "global_filter_has_sales": {"0", "1"},
        "global_filter_operational_exclusion": {"KEEP"},
    }


def test_global_dataset_uses_global_scope_exact_metrics_and_bounded_pagination():
    _GLOBAL_QUERY_CACHE.clear()
    bq = TraceFakeBQ()
    bq.response_map = {
        "AS base_contacts": [{
            "base_contacts": 1004, "base_sellers": 3, "base_sellers_with_contact": 2,
            "filtered_contacts": 1004, "eligible_sellers": 3, "final_contacts": 3,
            "final_sellers_with_contact": 2, "sellers_with_multiple_contacts": 1,
        }],
        "GROUPING SETS": [
            {"dimension": "country", "value": "Chile", "sellers": 2, "contacts": 2},
            {"dimension": "country", "value": "Perú", "sellers": 2, "contacts": 2},
        ],
        "UNNEST([": [{"dimension": "country", "value": "Chile", "sellers": 2}],
        "LIMIT @limit OFFSET @offset": [{"Pais": "Chile", "Nombre": "A", "Rut": "1", "src_id": "S1"}],
    }
    service = TraceService(bq)

    result = service.global_dataset("all", {}, page=2)

    assert result["scope"] == "all"
    assert result["columns"] == GLOBAL_AUDIENCE_COLUMNS
    assert result["metrics"]["foundSellers"] == 3
    assert result["metrics"]["eligibleSellers"] == 3
    assert result["metrics"]["sellersWithoutContact"] == 1
    assert result["metrics"]["sellersWithMultipleContacts"] == 1
    assert result["metrics"]["reconciled"] is True
    assert sum(item["sellers"] for item in result["charts"]["country"]) == 4
    assert result["pagination"] == {
        "page": 2, "page_size": 500, "total_rows": 1004,
        "total_sellers": 3, "total_pages": 3,
    }
    assert len(bq.queries) == 4
    page_sql, page_params, _timeout = next(
        query for query in bq.queries if "LIMIT @limit OFFSET @offset" in query[0]
    )
    assert "ORDER BY Pais, src_id, contacto, email, phone, Nombre, Rut" in page_sql
    assert next(param.value for param in page_params if param.name == "limit") == 500
    assert next(param.value for param in page_params if param.name == "offset") == 500

    service.global_dataset("all", {}, page=2)
    assert len(bq.queries) == 4


def test_global_dataset_combines_filters_and_counts_sellers_by_src_id():
    _GLOBAL_QUERY_CACHE.clear()
    bq = TraceFakeBQ()
    bq.response_map = {
        "AS base_contacts": [{
            "base_contacts": 3, "base_sellers": 2, "base_sellers_with_contact": 2,
            "filtered_contacts": 2, "eligible_sellers": 1, "final_contacts": 2,
            "final_sellers_with_contact": 1, "sellers_with_multiple_contacts": 1,
            "stage_0_before_sellers": 2, "stage_0_remaining_sellers": 1,
            "stage_0_before_contacts": 3, "stage_0_remaining_contacts": 2,
            "stage_1_before_sellers": 1, "stage_1_remaining_sellers": 1,
            "stage_1_before_contacts": 2, "stage_1_remaining_contacts": 2,
        }],
        "GROUPING SETS": [{"dimension": "country", "value": "Chile", "sellers": 1, "contacts": 2}],
        "UNNEST([": [
            {"dimension": "country", "value": "Chile", "sellers": 1},
            {"dimension": "operational_exclusion", "value": "EXCLUDE", "sellers": 1},
            {"dimension": "operational_exclusion", "value": "KEEP", "sellers": 1},
        ],
        "LIMIT @limit OFFSET @offset": [{"Pais": "Chile", "src_id": "S1"}, {"Pais": "Chile", "src_id": "S1"}],
    }
    filters = {"country": ["Chile"], "operational_exclusion": ["KEEP"]}

    result = TraceService(bq).global_dataset("Chile", filters, page=1)

    assert result["pagination"]["total_rows"] == 2
    assert result["pagination"]["total_sellers"] == 1
    assert result["metrics"]["foundSellers"] == 2
    assert result["metrics"]["eligibleSellers"] == 1
    assert result["metrics"]["excludedSellers"] == 1
    assert result["metrics"]["reconciled"] is True
    assert [stage["rule"] for stage in result["stages"]] == [
        "country", "operational_exclusion", "contact_channel",
    ]
    assert result["facets"]["country"] == [{"value": "Chile", "sellers": 1}]
    assert result["facets"]["operational_exclusion"] == [
        {"value": "EXCLUDE", "sellers": 1}, {"value": "KEEP", "sellers": 1},
    ]
    facet_sql = next(sql for sql, _params, _timeout in bq.queries if "UNNEST([" in sql)
    country_facet = facet_sql.split("STRUCT('country' AS dimension", 1)[1].split(
        "STRUCT('operational_exclusion' AS dimension", 1
    )[0]
    operational_facet = facet_sql.split(
        "STRUCT('operational_exclusion' AS dimension", 1
    )[1].split("]) AS facet", 1)[0]
    assert "global_filter_country" not in country_facet
    assert "global_filter_operational_exclusion" in country_facet
    assert "global_filter_country" in operational_facet
    assert "global_filter_operational_exclusion" not in operational_facet
    assert len(bq.queries) == 4
