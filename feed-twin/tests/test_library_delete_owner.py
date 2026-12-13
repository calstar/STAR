"""Only whoever added a library artifact may delete it."""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.main import ACCESS, app, library

client = TestClient(app)
ALICE = {"X-Auth-Email": "alice@example.com"}
BOB = {"X-Auth-Email": "bob@example.com"}


def _upload(headers: dict[str, str]) -> str:
    data = json.dumps({"nodes": [], "edges": [], "note": uuid.uuid4().hex}).encode()
    made = client.post(
        "/api/library/diagrams",
        files={"file": ("blank.json", data, "application/json")},
        headers=headers,
    )
    assert made.status_code == 200, made.text
    return str(made.json()["artifact"]["id"])


def _listed(artifact_id: str) -> bool:
    return any(a["id"] == artifact_id for a in client.get("/api/library").json())


def test_only_the_adder_deletes() -> None:
    mine = _upload(ALICE)
    refused = client.delete(f"/api/library/{mine}", headers=BOB)
    assert refused.status_code == 403
    assert "added" in refused.json()["detail"]
    assert _listed(mine)
    assert client.delete(f"/api/library/{mine}", headers=ALICE).status_code == 200
    assert not _listed(mine)


def test_an_unowned_artifact_is_for_admins(monkeypatch: pytest.MonkeyPatch) -> None:
    old = _upload(ALICE)
    library.drop_record(ACCESS, old)  # as every artifact added before this change
    assert client.delete(f"/api/library/{old}", headers=ALICE).status_code == 403
    assert _listed(old)
    monkeypatch.setenv("STAR_ADMINS", "bob@example.com")
    assert client.delete(f"/api/library/{old}", headers=BOB).status_code == 200
