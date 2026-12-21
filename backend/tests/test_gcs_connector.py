import pytest

from backend.connectors.gcs_connector import GCSConnector


class FakeBlob:
    def __init__(self):
        self.metadata = None
        self.uploaded = None
        self.deleted = False

    def upload_from_string(self, content, content_type):
        self.uploaded = (content, content_type)

    def delete(self):
        self.deleted = True


class FakeBucket:
    def __init__(self):
        self.blobs = {}

    def blob(self, path):
        return self.blobs.setdefault(path, FakeBlob())


class FakeStorageClient:
    def __init__(self):
        self.fake_bucket = FakeBucket()

    def bucket(self, name):
        assert name == "amplify-envios-manuales"
        return self.fake_bucket


def test_upload_bytes_preserves_content_type_and_metadata():
    client = FakeStorageClient()
    connector = GCSConnector(bucket="amplify-envios-manuales", client=client)

    connector.upload_bytes(
        "solicitudes/REQ_20261215_A1/original.xlsx",
        b"synthetic xlsx content",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        metadata={"nombre_archivo_original": "prueba.xlsx"},
    )

    blob = client.fake_bucket.blobs["solicitudes/REQ_20261215_A1/original.xlsx"]
    assert blob.uploaded == (
        b"synthetic xlsx content",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    assert blob.metadata == {"nombre_archivo_original": "prueba.xlsx"}


def test_upload_text_keeps_utf8_and_content_type():
    client = FakeStorageClient()
    connector = GCSConnector(bucket="amplify-envios-manuales", client=client)

    connector.upload_text("diagnosticos/test.html", "revisión", "text/html")

    assert client.fake_bucket.blobs["diagnosticos/test.html"].uploaded == (
        "revisión".encode("utf-8"),
        "text/html",
    )


def test_delete_removes_the_requested_object():
    client = FakeStorageClient()
    connector = GCSConnector(bucket="amplify-envios-manuales", client=client)

    connector.delete("solicitudes/REQ_20261215_A1/original.xlsx")

    assert client.fake_bucket.blobs[
        "solicitudes/REQ_20261215_A1/original.xlsx"
    ].deleted


def test_desde_settings_rejects_missing_bucket():
    with pytest.raises(ValueError, match="ENVIOS_GCS_BUCKET"):
        GCSConnector.desde_settings(type("Settings", (), {"ENVIOS_GCS_BUCKET": " "})())


def test_desde_settings_uses_application_default_credentials(monkeypatch):
    client = FakeStorageClient()
    calls = {}

    def fake_storage_client(project, credentials):
        calls["project"] = project
        calls["credentials"] = credentials
        return client

    monkeypatch.setattr("google.cloud.storage.Client", fake_storage_client)
    connector = GCSConnector.desde_settings(
        type("Settings", (), {"ENVIOS_GCS_BUCKET": "amplify-envios-manuales"})()
    )

    assert connector.bucket_name == "amplify-envios-manuales"
    assert calls == {"project": None, "credentials": None}
