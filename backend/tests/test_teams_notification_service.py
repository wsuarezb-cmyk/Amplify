import json
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

from backend.services.teams_notification_service import (
    TeamsNotificationError, TeamsNotificationService, build_teams_payload,
    normalize_recipients, service_from_settings,
)


def reconciliation():
    return {
        "reconciliation_id": "REC-1",
        "audience_id": "AUD-1",
        "template": "weekly_campaign",
        "uploaded_at": datetime(2026, 11, 19, 14, 0, tzinfo=timezone.utc),
        "uploaded_by": "operator@falabella.com",
        "expected_sellers": 100,
        "present_sellers": 93,
        "missing_sellers": 7,
        "seller_coverage_rate": 0.93,
        "expected_contacts": 120,
        "present_contacts": 110,
        "missing_contacts": 10,
    }


def test_normalize_recipients_deduplicates_and_checks_configured_domain():
    assert normalize_recipients(
        [" First.Last@Falabella.com ", "first.last@falabella.com", "second@falabella.com"],
        "falabella.com",
    ) == ["first.last@falabella.com", "second@falabella.com"]


@pytest.mark.parametrize("recipients,domains", [
    ([], "falabella.com"),
    (["not-an-email"], "falabella.com"),
    (["person@example.com"], "falabella.com"),
    (["person@falabella.com"], ""),
])
def test_normalize_recipients_rejects_empty_invalid_or_unauthorized(recipients, domains):
    with pytest.raises((ValueError, TeamsNotificationError)):
        normalize_recipients(recipients, domains)


def test_normalize_recipients_rejects_malformed_domain_configuration():
    for domain in [".falabella.com", "falabella..com", "-falabella.com", "falabella-"]:
        with pytest.raises(TeamsNotificationError, match="dominios autorizados"):
            normalize_recipients(["ana@falabella.com"], domain)


def test_normalize_recipients_enforces_maximum_after_deduplication():
    with pytest.raises(ValueError, match="hasta 1 destinatarios"):
        normalize_recipients(["one@falabella.com", "two@falabella.com"], "falabella.com", 1)


def test_normalize_recipients_rejects_emails_longer_than_rfc_limit():
    with pytest.raises(ValueError, match="Revisa los correos"):
        normalize_recipients([f"{'a' * 250}@falabella.com"], "falabella.com")


def test_build_payload_has_mentions_and_send_result_summary():
    payload = build_teams_payload(
        reconciliation(), ["ana.lopez@falabella.com", "pablo@falabella.com"],
        "operator@falabella.com",
        {"ana.lopez@falabella.com": "Ana Maria Leguizamon Alarcon"},
    )
    card = payload["adaptive_card"]
    entities = card["msteams"]["entities"]

    assert len(entities) == 2
    assert entities[0]["text"] == "<at>Ana María</at>"
    assert entities[0]["mentioned"]["id"] == "ana.lopez@falabella.com"
    card_text = str(card)
    assert "📊 Resultado del envío de comunicación" in card_text
    assert "Hola, <at>Ana María</at>, <at>Pablo</at>:" in card_text
    assert "El procesamiento de tu solicitud ha finalizado." in card_text
    assert "**📩 Comunicación:** weekly_campaign" in card_text
    assert "**📅 Fecha de procesamiento:** 19/11/2026, 14:00 h" in card_text
    assert "**👤 Solicitado por:** operator@falabella.com" in card_text
    assert "**Sellers considerados para el envío:** 100" in card_text
    assert "**Sellers que recibieron la comunicación:** 93" in card_text
    assert "**Cobertura del envío:** 93 %" in card_text
    assert "IDs, Sellers que no les llegó el mensaje" not in card_text
    assert payload["missing_contacts"] == 10
    assert "file" not in payload and "content_base64" not in payload


def test_build_payload_formats_large_counts_and_zero_coverage():
    data = reconciliation()
    data.update({"expected_sellers": 5126, "present_sellers": 0, "seller_coverage_rate": 0})

    card = build_teams_payload(
        data, ["ana.lopez@falabella.com"], "operator@falabella.com",
    )["adaptive_card"]
    card_text = str(card)

    assert "**Sellers considerados para el envío:** 5.126" in card_text
    assert "**Sellers que recibieron la comunicación:** 0" in card_text
    assert "**Cobertura del envío:** 0 %" in card_text
    assert "Hola, <at>Ana</at>:" in card_text


def test_notify_posts_card_to_https_webhook_and_does_not_log_secret_or_recipients(caplog):
    caplog.set_level("INFO", logger="backend.services.teams_notification_service")
    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def opener(request, timeout):
        calls.append((request, timeout))
        return Response()

    service = TeamsNotificationService(
        "https://flow.example.test/trigger?sig=private",
        "falabella.com", opener=opener,
    )
    result = service.notify(
        reconciliation(), ["ana@falabella.com"], "operator@falabella.com",
        country_channel="CL",
    )
    request, timeout = calls[0]
    body = json.loads(request.data)

    assert request.method == "POST"
    assert request.get_header("Content-type") == "application/json"
    assert timeout == 15
    assert body["reconciliation_id"] == "REC-1"
    assert result["status"] == "accepted"
    assert "sig=private" not in caplog.text
    assert "ana@falabella.com" not in caplog.text
    assert "country_channel=CL" in caplog.text


def test_notify_rejects_missing_or_non_https_webhook_without_posting():
    for webhook_url in ["", "http://flow.example.test/trigger", "https://["]:
        service = TeamsNotificationService(webhook_url, "falabella.com")
        with pytest.raises(TeamsNotificationError, match="no está configurada"):
            service.notify(
                reconciliation(), ["ana@falabella.com"], "operator@falabella.com",
                country_channel="CL",
            )


def test_notify_converts_transport_errors_to_safe_message(caplog):
    def opener(_request, timeout):
        raise URLError("private response detail")

    service = TeamsNotificationService(
        "https://flow.example.test/trigger?sig=private", "falabella.com", opener=opener,
    )
    with pytest.raises(TeamsNotificationError, match="Intenta nuevamente"):
        service.notify(
            reconciliation(), ["ana@falabella.com"], "operator@falabella.com",
            country_channel="CL",
        )

    assert "sig=private" not in caplog.text
    assert "private response detail" not in caplog.text
    assert "ana@falabella.com" not in caplog.text


def test_notify_logs_http_status_without_webhook_or_response_body(caplog):
    caplog.set_level("WARNING", logger="backend.services.teams_notification_service")

    def opener(_request, timeout):
        raise HTTPError(
            "https://flow.example.test/trigger?sig=private", 403, "Forbidden", {},
            BytesIO(b"private response detail"),
        )

    service = TeamsNotificationService(
        "https://flow.example.test/trigger?sig=private", "falabella.com", opener=opener,
    )
    with pytest.raises(TeamsNotificationError, match="Intenta nuevamente"):
        service.notify(
            reconciliation(), ["ana@falabella.com"], "operator@falabella.com",
            country_channel="PE",
        )

    assert "http_status=403" in caplog.text
    assert "sig=private" not in caplog.text
    assert "private response detail" not in caplog.text
    assert "ana@falabella.com" not in caplog.text


def test_notify_uses_directory_names_and_falls_back_to_email_alias():
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    payloads = []

    def opener(request, timeout):
        payloads.append(json.loads(request.data))
        return Response()

    service = TeamsNotificationService("https://flow.example.test/hook", "falabella.com", opener=opener)
    service.notify(
        reconciliation(), ["ana@falabella.com", "jose.perez@falabella.com"],
        "operator@falabella.com", {"ana@falabella.com": "Ana María"}, country_channel="CL",
    )

    mentions = payloads[0]["adaptive_card"]["msteams"]["entities"]
    assert mentions[0]["mentioned"]["name"] == "Ana María"
    assert mentions[1]["mentioned"]["name"] == "Jose"


def test_mention_text_escapes_special_characters_in_directory_names():
    payload = build_teams_payload(
        reconciliation(), ["ana@falabella.com"], "operator@falabella.com",
        {"ana@falabella.com": "Ana <Team> & Ops"},
    )

    assert payload["adaptive_card"]["msteams"]["entities"][0]["text"] == "<at>Ana &lt;Team&gt;</at>"


@pytest.mark.parametrize(("country", "expected_setting"), [
    ("CL", "TRACE_TEAMS_ALERT_WEBHOOK_URL_CL"),
    ("PE", "TRACE_TEAMS_ALERT_WEBHOOK_URL_PE"),
    ("CO", "TRACE_TEAMS_ALERT_WEBHOOK_URL_CO"),
])
def test_service_from_settings_selects_only_the_country_webhook(country, expected_setting):
    values = {
        "TRACE_TEAMS_ALERT_WEBHOOK_URL_CL": "https://cl.example.test/hook",
        "TRACE_TEAMS_ALERT_WEBHOOK_URL_PE": "https://pe.example.test/hook",
        "TRACE_TEAMS_ALERT_WEBHOOK_URL_CO": "https://co.example.test/hook",
        "TRACE_TEAMS_ALLOWED_EMAIL_DOMAINS": "falabella.com",
        "TRACE_TEAMS_MAX_RECIPIENTS": 20,
        "TRACE_TEAMS_TIMEOUT_SECONDS": 15,
    }

    service = service_from_settings(SimpleNamespace(**values), country)

    assert service.webhook_url == values[expected_setting]


def test_service_from_settings_does_not_fallback_when_country_webhook_is_missing():
    settings = SimpleNamespace(
        TRACE_TEAMS_ALERT_WEBHOOK_URL="https://legacy.example.test/hook",
        TRACE_TEAMS_ALERT_WEBHOOK_URL_CL="https://cl.example.test/hook",
        TRACE_TEAMS_ALERT_WEBHOOK_URL_PE="",
        TRACE_TEAMS_ALERT_WEBHOOK_URL_CO="https://co.example.test/hook",
        TRACE_TEAMS_ALLOWED_EMAIL_DOMAINS="falabella.com",
        TRACE_TEAMS_MAX_RECIPIENTS=20,
        TRACE_TEAMS_TIMEOUT_SECONDS=15,
    )
    service = service_from_settings(settings, "PE")
    calls = []

    def opener(request, timeout):
        calls.append((request, timeout))

    service.opener = opener

    with pytest.raises(TeamsNotificationError, match="no está configurada"):
        service.notify(
            reconciliation(), ["ana@falabella.com"], "operator@falabella.com",
            country_channel="PE",
        )
    assert calls == []