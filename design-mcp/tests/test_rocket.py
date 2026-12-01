"""The OpenRocket-tab tools: build, test and save a rocket, against fake apps."""

from __future__ import annotations

import json

import httpx

ROCKET = {
    "version": 1,
    "rocket": {
        "id": "r",
        "type": "rocket",
        "name": "Agent rocket",
        "params": {},
        "children": [{"id": "s", "type": "stage", "name": "Sustainer", "params": {}, "children": []}],
    },
    "motorConfigs": [
        {"id": "c1", "name": "", "default": True, "stages": {"0": True}, "motors": {"m": {"designation": "C6"}}},
        {"id": "c2", "name": "Big", "default": False, "stages": {"0": True}, "motors": {"m": {"designation": "D12"}}},
    ],
    "selectedConfig": "c1",
}


def analysis(cal: float) -> dict:
    return {
        "length": 0.43,
        "maxDiameter": 0.025,
        "cg": {"x": 0.26, "mass": 0.07},
        "cgEmpty": {"x": 0.2, "mass": 0.05},
        "cp": {"x": 0.32, "cna": 12.0},
        "stability": {"calibers": cal, "percent": cal * 6},
        "cd": {"total": 0.6},
        "components": [{"id": "n", "name": "Nose", "type": "nosecone", "x": 0, "length": 0.1, "mass": 0.01}],
        "figure": {
            "bounds": {"xmin": 0, "xmax": 0.43, "ymin": -0.03, "ymax": 0.03},
            "shapes": [{"id": "b", "kind": "body", "points": [[0, 0], [0.1, 0.0125], [0.43, 0.0125], [0.43, -0.0125]]}],
        },
        "resolved": {"n": {"radius": 0.0125}},
        "warnings": [],
    }


def ork_fakes(harness, *, fail: bool = False):
    """/api/ork/analyze answering by motor configuration; records what it was asked."""
    asked: list[dict] = []

    def analyze(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        asked.append(body)
        if fail:
            return httpx.Response(422, json={"detail": "fin set has no fins"})
        cid = body["conditions"]["configId"]
        return httpx.Response(200, json=analysis({"c1": 1.6, "c2": 0.8}.get(cid, 1.0)))

    harness.fake.on("openrocket", "POST", "/api/ork/analyze", analyze)
    return asked


async def test_analyze_tests_every_motor_configuration_and_draws_it(harness):
    asked = ork_fakes(harness)
    result = await harness.call("openrocket_analyze_rocket", {"document": ROCKET})
    assert not result["isError"], result["content"]
    kinds = [c["type"] for c in result["content"]]
    assert "image" in kinds, "the side view comes back as a picture"
    out = json.loads([c["text"] for c in result["content"] if c["type"] == "text"][-1])
    rows = {r["configId"]: r for r in out["configurations"]}
    assert rows["c1"]["stabilityCal"] == 1.6 and rows["c1"]["selected"]
    assert rows["c2"]["stabilityCal"] == 0.8 and rows["c2"]["label"] == "Big"
    assert rows["c1"]["label"] == "C6", "an unnamed configuration is named by its motors"
    assert "figure" not in out["selected"] and "resolved" not in out["selected"], "the big parts stay out"
    assert {a["conditions"]["configId"] for a in asked} == {"c1", "c2"}
    assert asked[0]["conditions"]["mach"] == 0.3


async def test_analyze_refuses_something_that_is_not_a_rocket(harness):
    ork_fakes(harness)
    result = await harness.call("openrocket_analyze_rocket", {"document": {"rocket": "nope"}})
    assert result["isError"]


async def test_save_makes_a_new_design_of_yours_and_links_to_its_openrocket_tab(harness):
    ork_fakes(harness)
    made: list[dict] = []
    freed: list[str] = []

    def create(req: httpx.Request) -> httpx.Response:
        made.append(json.loads(req.content))
        return httpx.Response(200, json={"id": "agent-rocket", "owner": "alice@berkeley.edu", "mine": True})

    harness.fake.on("openrocket", "POST", "/api/documents", create)
    harness.fake.on(
        "openrocket",
        "DELETE",
        "/api/documents/agent-rocket/checkout",
        lambda req: (freed.append(req.headers["X-Auth-Email"]), httpx.Response(200, json={"ok": True}))[1],
    )
    out = await harness.call_json("openrocket_save_rocket", {"document": ROCKET, "name": "Agent rocket"})
    assert made == [{"name": "Agent rocket", "config": {"version": 1, "openrocket": ROCKET}}]
    assert freed == ["alice@berkeley.edu"], "left free for the browser to take"
    assert out["saved"] == "new design" and out["design_id"] == "agent-rocket"
    assert out["open"] == "https://openrocket.example/?design=agent-rocket&tab=openrocket"
    creates = [r for r in harness.fake.seen if r.method == "POST" and r.url.path == "/api/documents"]
    assert creates[0].headers["X-Auth-Email"] == "alice@berkeley.edu", "saved as the token's owner"


async def test_save_into_a_design_keeps_its_cad_and_recovery_and_versions_it(harness):
    ork_fakes(harness)
    calls: list[tuple[str, str]] = []
    saved: dict = {}
    base = "/api/documents/main"
    existing = {"version": 1, "cad": {"modelId": "le4"}, "recovery": {"x": 1}, "openrocket": None}

    def rec(name, resp):
        def h(req):
            calls.append((req.method, name))
            if req.content:
                saved[name] = json.loads(req.content)
            return httpx.Response(200, json=resp)

        return h

    harness.fake.on("openrocket", "GET", f"{base}/checkout", rec("state", {"lockedBy": None}))
    harness.fake.on("openrocket", "GET", f"{base}/load", rec("load", {"config": existing}))
    harness.fake.on("openrocket", "POST", f"{base}/checkout", rec("take", {"lockedByMe": True}))
    harness.fake.on("openrocket", "POST", f"{base}/autosave", rec("autosave", {"ok": True}))
    harness.fake.on("openrocket", "POST", f"{base}/flush", rec("flush", {"ok": True}))
    harness.fake.on("openrocket", "DELETE", f"{base}/checkout", rec("release", {"ok": True}))
    out = await harness.call_json(
        "openrocket_save_rocket", {"document": ROCKET, "design_id": "main", "owner": "bob@berkeley.edu"}
    )
    assert [n for _, n in calls] == ["state", "load", "take", "autosave", "flush", "release"]
    assert saved["autosave"]["config"] == {**existing, "openrocket": ROCKET}
    assert saved["flush"] == saved["autosave"]
    assert out["saved"] == "rocket replaced"
    assert out["open"] == "https://openrocket.example/?design=main&owner=bob%40berkeley.edu&tab=openrocket"


async def test_save_refuses_a_design_checked_out_by_someone_or_by_your_own_browser(harness):
    ork_fakes(harness)
    base = "/api/documents/main"
    writes: list[str] = []
    harness.fake.on(
        "openrocket", "POST", f"{base}/autosave", lambda r: (writes.append("x"), httpx.Response(200, json={}))[1]
    )
    for state, who in (
        ({"lockedBy": "bob@berkeley.edu", "lockedByName": "Bob", "lockedByMe": False}, "Bob"),
        ({"lockedBy": "alice@berkeley.edu", "lockedByMe": True}, "you, in a browser"),
    ):
        harness.fake.on("openrocket", "GET", f"{base}/checkout", lambda r, s=state: httpx.Response(200, json=s))
        result = await harness.call("openrocket_save_rocket", {"document": ROCKET, "design_id": "main"})
        assert result["isError"]
        assert who in result["content"][0]["text"]
    assert writes == [], "nothing was saved"


async def test_save_refuses_a_rocket_the_analysis_rejects(harness):
    ork_fakes(harness, fail=True)
    made: list[int] = []
    harness.fake.on("openrocket", "POST", "/api/documents", lambda r: (made.append(1), httpx.Response(200, json={}))[1])
    result = await harness.call("openrocket_save_rocket", {"document": ROCKET, "name": "Bad"})
    assert result["isError"] and "fin set has no fins" in result["content"][0]["text"]
    assert made == []


async def test_get_rocket_says_when_a_design_has_none(harness):
    harness.fake.on(
        "openrocket", "GET", "/api/documents/cad-only/load", lambda r: httpx.Response(200, json={"config": {"cad": {}}})
    )
    result = await harness.call("openrocket_get_rocket", {"design_id": "cad-only"})
    assert result["isError"] and "no OpenRocket-tab rocket" in result["content"][0]["text"]
