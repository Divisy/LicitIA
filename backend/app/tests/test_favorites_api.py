"""Tests for favorites API."""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_list_favorites_requires_email():
    response = client.get("/api/v1/favorites")
    assert response.status_code == 400


def test_list_favorites_empty_for_new_user():
    response = client.get(
        "/api/v1/favorites",
        params={"owner_email": "direccion@exury.io"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["items"] == []


def test_merge_favorites_stores_refs():
    tender_id = "11111111-1111-1111-1111-111111111111"
    response = client.post(
        "/api/v1/favorites/merge?owner_email=merge-test@exury.io",
        json={
            "items": [
                {
                    "tender_id": tender_id,
                    "external_id": "CO1.REQ.999",
                    "reference": "LP-MERGE-2026",
                }
            ]
        },
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["tender_id"] == tender_id

    listed = client.get(
        "/api/v1/favorites",
        params={"owner_email": "merge-test@exury.io"},
    )
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1