"""The team's designs: pid-designer's STAR set, with nothing hidden.

EngineDesign runs ``lib/stardesign``'s curated mode with ``private`` off, as
star-openrocket and feed-twin do:

* Admins choose a STAR set (and a main design, always in it) that heads
  everyone's list -- the design the whole team wants is not in somebody's folder.
* Your list is the STAR set, your own and those shared with you. Everyone
  else's is in ``/browse`` -- for admins too, who may edit any of it.
* Every design may be opened and copied by anyone. Editing is its creator, its
  share list and admins; anyone may ask to edit, and the creator or an admin
  approves.

pid-designer runs the same mode with ``private`` on; its own suite holds that.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("fastapi", reason="API tests need fastapi")
pytest.importorskip("httpx", reason="fastapi TestClient needs httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.routers import documents  # noqa: E402

app = FastAPI()
app.include_router(documents.router)

A = {"X-Auth-Email": "alice@berkeley.edu"}
B = {"X-Auth-Email": "bob@berkeley.edu"}
ADMIN = {"X-Auth-Email": "admin@berkeley.edu"}
OWNER_A = {"owner": "alice@berkeley.edu"}
BASE = "/api/engine/documents"


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("USERDATA_DIR", str(tmp_path))
    monkeypatch.setenv("STAR_ADMINS", "admin@berkeley.edu")
    monkeypatch.setattr(documents.store, "micro_interval", 0)
    documents.store.last_micro.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _create(client, headers, name):
    r = client.post(BASE, headers=headers, json={"name": name, "config": {"v": 1}})
    assert r.status_code == 200, r.text
    doc_id = r.json()["id"]
    client.delete(f"{BASE}/{doc_id}/checkout", headers=headers)
    return doc_id


def _listed(client, headers):
    return {(d["owner"], d["id"]) for d in client.get(BASE, headers=headers).json()}


def _browsed(client, headers):
    return {
        (g["owner"], d["id"]): d
        for g in client.get(f"{BASE}/browse", headers=headers).json()
        for d in g["designs"]
    }


def test_engine_design_ships_the_team_mode():
    """What is under test is backend/routers/documents.py, not a fixture."""
    s = documents.store
    assert (s.curated, s.private, s.featured, s.main_admin_only, s.open_to_all) == (
        True, False, True, False, False,
    )


def test_nothing_is_hidden_and_the_rest_is_in_browse(client):
    """Bob's list is his own; Alice's design is in browse, and he can open it."""
    a_id = _create(client, A, "Ethalox doublet")
    b_id = _create(client, B, "Bob's")
    alice = ("alice@berkeley.edu", a_id)

    assert _listed(client, B) == {("bob@berkeley.edu", b_id)}
    row = _browsed(client, B)[alice]
    assert (row["editable"], row["star"], row["requestedByMe"]) == (False, False, False)
    assert client.get(f"{BASE}/{a_id}/load", headers=B, params=OWNER_A).json()["config"] == {"v": 1}
    assert client.post(f"{BASE}/copy", headers=B,
                       json={"owner": "alice@berkeley.edu", "id": a_id}).status_code == 200
    # Looking is not editing.
    assert client.post(f"{BASE}/{a_id}/checkout", headers=B, params=OWNER_A).status_code == 403


def test_a_star_design_heads_everyones_list(client):
    a_id = _create(client, A, "Ethalox doublet")
    alice = ("alice@berkeley.edu", a_id)
    assert client.put(f"{BASE}/{a_id}/star", headers=B, params=OWNER_A).status_code == 403
    assert client.put(f"{BASE}/{a_id}/star", headers=ADMIN, params=OWNER_A).status_code == 200

    rows = client.get(BASE, headers=B).json()
    assert [(d["owner"], d["id"], d["star"], d["editable"]) for d in rows] == [
        (*alice, True, False),
    ]
    assert alice not in _browsed(client, B)

    client.delete(f"{BASE}/{a_id}/star", headers=ADMIN, params=OWNER_A)
    assert alice not in _listed(client, B)
    assert alice in _browsed(client, B)


def test_the_main_design_opens_first_for_everyone(client):
    a_id = _create(client, A, "Ethalox doublet")
    r = client.put(f"{BASE}/featured", headers=ADMIN,
                   json={"owner": "alice@berkeley.edu", "id": a_id})
    assert r.status_code == 200, r.text
    rows = client.get(BASE, headers=B).json()
    assert rows[0]["id"] == a_id and rows[0]["featured"] and rows[0]["star"]
    got = client.get(f"{BASE}/featured", headers=B).json()
    assert (got["curated"], got["private"], got["isAdmin"]) == (True, False, False)


def test_ask_to_edit_from_browse_and_be_approved(client):
    """The whole loop: Bob finds Alice's design in browse, asks, Alice approves,
    and it moves into his list, editable."""
    a_id = _create(client, A, "Ethalox doublet")
    alice = ("alice@berkeley.edu", a_id)

    assert client.post(f"{BASE}/{a_id}/access", headers=B, params=OWNER_A).status_code == 200
    assert _browsed(client, B)[alice]["requestedByMe"] is True
    asks = client.get(f"{BASE}/requests", headers=A).json()
    assert [(r["id"], r["email"]) for r in asks] == [(a_id, "bob@berkeley.edu")]
    # Nobody else may answer it -- not even Bob.
    assert client.post(f"{BASE}/{a_id}/access/approve", headers=B, params=OWNER_A,
                       json={"email": "bob@berkeley.edu"}).status_code == 403

    r = client.post(f"{BASE}/{a_id}/access/approve", headers=A,
                    json={"email": "bob@berkeley.edu"})
    assert r.status_code == 200 and r.json()["sharedWith"] == ["bob@berkeley.edu"]
    assert alice in _listed(client, B) and alice not in _browsed(client, B)
    assert client.post(f"{BASE}/{a_id}/checkout", headers=B, params=OWNER_A).status_code == 200


def test_an_admins_list_is_not_everyone_elses(client):
    """Admins may edit everything, but their list is still STAR, theirs and
    shared: the rest is browse, where it opens editable for them."""
    a_id = _create(client, A, "Ethalox doublet")
    alice = ("alice@berkeley.edu", a_id)
    assert alice not in _listed(client, ADMIN)
    assert _browsed(client, ADMIN)[alice]["editable"] is True
