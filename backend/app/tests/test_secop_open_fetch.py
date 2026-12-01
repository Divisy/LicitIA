"""The MVP fetch keeps processes that are still open, whatever their publication date."""
from datetime import datetime
from unittest.mock import patch

from app.config import settings
from app.services.secop_client import fetch_mvp_secop_tenders, fetch_recent_tenders


def _row(external_id: str, published_at: str) -> dict:
    return {
        "id_del_proceso": external_id,
        "entidad": "INSTITUTO DE DESARROLLO URBANO",
        "referencia_del_proceso": external_id,
        "fecha_de_publicacion_del": published_at,
        "estado_del_procedimiento": "Publicado",
        "estado_de_apertura_del_proceso": "Abierto",
        "modalidad_de_contratacion": "Licitación pública Obra Publica",
        "nombre_del_procedimiento": "Obra pública",
    }


class _Response:
    def __init__(self, rows: list[dict]):
        self.status_code = 200
        self._rows = rows

    def raise_for_status(self) -> None:
        return None

    def json(self) -> list[dict]:
        return self._rows


def _patch_secop(monkeypatch, rows: list[dict]) -> list:
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(params)
        return _Response(rows)

    monkeypatch.setattr(settings, "SECOP_DATASET_ID", "p6dx-8zbt")
    monkeypatch.setattr(settings, "SECOP_BASE_URL", "https://www.datos.gov.co/resource")
    monkeypatch.setattr(settings, "SECOP_APP_TOKEN", None)
    monkeypatch.setattr("app.services.secop_client.requests.get", fake_get)
    return calls


def test_open_fetch_keeps_a_process_published_months_ago(monkeypatch):
    rows = [
        _row("CO1.REQ.NEW", "2026-11-20T10:00:00"),
        _row("CO1.REQ.OLD", "2026-07-27T15:21:01"),
    ]
    calls = _patch_secop(monkeypatch, rows)

    tenders = fetch_recent_tenders(
        since_timestamp=None,
        contract_modality="Licitación pública Obra Publica",
        estado="Publicado",
        apertura_estado="Abierto",
    )

    assert {tender.external_id for tender in tenders} == {"CO1.REQ.NEW", "CO1.REQ.OLD"}
    assert len(calls) == 1


def test_a_publication_window_still_drops_older_rows(monkeypatch):
    rows = [
        _row("CO1.REQ.NEW", "2026-11-20T10:00:00"),
        _row("CO1.REQ.OLD", "2026-07-27T15:21:01"),
    ]
    _patch_secop(monkeypatch, rows)

    tenders = fetch_recent_tenders(
        since_timestamp=datetime(2026, 11, 1),
        contract_modality="Licitación pública Obra Publica",
        estado="Publicado",
        apertura_estado="Abierto",
    )

    assert [tender.external_id for tender in tenders] == ["CO1.REQ.NEW"]


@patch("app.services.secop_client.fetch_recent_tenders")
def test_mvp_fetch_asks_for_every_open_process(mock_fetch):
    mock_fetch.return_value = []

    fetch_mvp_secop_tenders()

    assert mock_fetch.call_count == 2
    modalities = set()
    for call in mock_fetch.call_args_list:
        assert call.kwargs["since_timestamp"] is None
        assert call.kwargs["estado"] == "Publicado"
        assert call.kwargs["apertura_estado"] == "Abierto"
        modalities.add(call.kwargs["contract_modality"])
    assert modalities == {
        "Concurso de méritos abierto",
        "Licitación pública Obra Publica",
    }
