"""A session belongs to whoever opened it: another caller who holds its id
cannot tick it, read its repro, or replace it."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.main import app

client = TestClient(app)
ALICE = {"X-Auth-Email": "alice@example.com"}
BOB = {"X-Auth-Email": "bob@example.com"}


def _open(headers: dict[str, str], **body: str) -> str:
    library = client.get("/api/library", headers=headers).json()
    diagram = next(
        a for a in library if a.get("source") == "shipped:copv_study_gn2.json"
    )["id"]
    made = client.post(f"/api/session?diagram={diagram}", json=body, headers=headers)
    assert made.status_code == 200, made.text
    return str(made.json()["id"])


def test_only_the_opener_reaches_a_session() -> None:
    sid = _open(ALICE)
    for method, path in (("post", "tick"), ("get", "repro")):
        kwargs = {"json": {"dt": 0.1}} if method == "post" else {}
        refused = getattr(client, method)(
            f"/api/session/{sid}/{path}", headers=BOB, **kwargs
        )
        assert refused.status_code == 403, path
        assert (
            getattr(client, method)(
                f"/api/session/{sid}/{path}", headers=ALICE, **kwargs
            ).status_code
            == 200
        )


def test_replaces_cannot_close_someone_elses_session() -> None:
    sid = _open(ALICE)
    library = client.get("/api/library", headers=BOB).json()
    diagram = next(
        a for a in library if a.get("source") == "shipped:copv_study_gn2.json"
    )["id"]
    refused = client.post(
        f"/api/session?diagram={diagram}", json={"replaces": sid}, headers=BOB
    )
    assert refused.status_code == 403
    assert (
        client.post(
            f"/api/session/{sid}/tick", json={"dt": 0.1}, headers=ALICE
        ).status_code
        == 200
    )
    assert _open(ALICE, replaces=sid)
