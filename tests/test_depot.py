"""What a car gets of gs-depot, and what it does not. Two fleets with a depot each, in a stand-in for the station's store;
stand-ins for the update server and for the signer's register. With the station's own programs: test_station.py."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import urllib.parse

import pytest

from gs_depot import form
from stand_ins import Store

UNITS = {"car-1": "main", "car-2": "main", "car-gone": "main", "car-o": "other"}


def token(device: str, **claims) -> str:
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{part({'alg': 'none'})}.{part({'sub': device, 'mender.device': True, **claims})}.c2ln"


class Deviceauth:
    """The two internal addresses of the update server's deviceauth, as 4.1.5 answers them, and the signer's register."""

    def __init__(self):
        self.devices = {f"id-{u}": {"id": f"id-{u}", "identity_data": {"device_id": u}, "status": "accepted"} for u in [*UNITS, "stranger"]}
        self.tokens = {token(d): 200 for d in self.devices}
        self.units = [{"unit": u, "fleet": f, "state": "revoked" if u == "car-gone" else "active"} for u, f in UNITS.items()]
        self.asked: list[str] = []
        self.away: set[str] = set()             # "verify", "devices", "register"; "!verify" ...: answers 500

    def __call__(self, url: str, headers: dict | None = None):
        at = urllib.parse.urlsplit(url)
        what = {"/api/internal/v1/devauth/tokens/verify": "verify", "/api/internal/v1/devauth/tenants//devices": "devices",
                "/v1/units": "register"}[at.path]
        self.asked.append(what)
        if what in self.away:
            raise ConnectionRefusedError("nobody there")
        if f"!{what}" in self.away:
            return 500, b""
        if f"?{what}" in self.away:
            return 200, b"<html>not what was asked</html>"
        if what == "verify":
            return self.tokens.get(headers["Authorization"].removeprefix("Bearer "), 401), b""
        if what == "devices":
            return 200, json.dumps([d for d in self.devices.values() if d["id"] in urllib.parse.parse_qs(at.query)["id"]]).encode()
        return 200, json.dumps({"units": self.units}).encode()


@pytest.fixture
def world(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from gs_depot import app as depot_app, who
    s = Store()
    for k, val in {"S3_ENDPOINT": s.url, "S3_ACCESS_KEY": "depot", "S3_SECRET_KEY": "its-own", "GS_DEPOT_PUBLIC": "https://station.example"}.items():
        monkeypatch.setenv(k, val)
    w = type("World", (), {})()
    w.auth, w.store = Deviceauth(), s
    monkeypatch.setattr(who, "transport", w.auth)
    depot_app.loads.clear()
    by = {"name": "alice", "role": "operator"}

    def store(kind="plugin", name="lamp", version="1.0.0", fleet="main", state=None, units=(), blob=None, **about):
        said = form.said({"kind": kind, "name": name, "version": version, "machine": "x86_64" if kind == "plugin" else "any",
                          "about": about, "source": {"repository": "https://code.example/lamp", "commit": "c" * 40}})
        file, data = form.signed_file(said), f"signed {name} {version}".encode()
        count = lambda f, d: {"file": f, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()}  # noqa: E731
        a = form.new(fleet, said, {**count(file, data), "artifact": f"a-{name}", "manifest_sha256": "0" * 64},
                     count("atlantis.ivxmap", blob) if blob else None, "2026-12-30T08:00:00+00:00", by)
        w.keep(a)
        if state:
            w.set(a, state, units=list(units))
        return a

    def set_(a, state, units=(), remove=False):
        w.keep(form.with_state(w.store.json(f"{a['fleet']}/{form.place(a)}/asset.json"), state, list(units), remove, "2026-12-30T09:00:00+00:00", by))
    w.keep = lambda a: s.objects.update({f"theia-depot/{a['fleet']}/{form.place(a)}/asset.json": json.dumps(a).encode()})
    w.set = set_
    w.lamp = lambda version="1.0.0", state="released", **k: store(version=version, state=state, **k)
    w.map = lambda **k: store("map", "atlantis", "2026-12-24", blob=b"tiles", **k)
    with TestClient(depot_app.app, follow_redirects=False) as c:
        w.http = c
        w.get = lambda where, unit="car-1", **h: c.get(where, headers={"Authorization": f"Bearer {token(f'id-{unit}')}", **h})
        w.names = lambda unit="car-1", kind="plugin": [(a["name"], a["version"], a["state"]) for a in w.get(
            f"/depot/v1/catalog?kind={kind}", unit).json()["assets"]]
        yield w
    s.shutdown()


path = form.place


def link(a: dict, part: str = "signed") -> str:
    return f"/depot/v1/file/{path(a)}/{a[part]['file']}"


def test_a_car_is_offered_what_its_fleet_released(world):
    a = world.lamp()
    r = world.get("/depot/v1/catalog?kind=plugin")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    said = r.json()
    assert (said["schema"], said["kind"]) == (1, "plugin")
    stored = world.store.json(f"main/{path(a)}/asset.json")
    assert said["assets"] == [{k: v for k, v in stored.items() if k not in ("units", "by", "history")}]
    assert world.get("/depot/v1/catalog?kind=map").json()["assets"] == []


def test_the_link_is_the_stores_own_for_ten_minutes_at_the_stations_name(world):
    a = world.map(state="released")
    for part in ("signed", "blob"):
        r = world.get(link(a, part), Host="evil.example", **{"X-Forwarded-Host": "evil.example"})
        assert r.status_code == 302 and r.headers["cache-control"] == "no-store"
        to = urllib.parse.urlsplit(r.headers["location"])
        asked = urllib.parse.parse_qs(to.query)
        assert (to.scheme, to.netloc, to.path) == ("https", "station.example", f"/theia-depot/main/{path(a)}/{a[part]['file']}")
        assert asked["X-Amz-Expires"] == ["600"] and asked["X-Amz-SignedHeaders"] == ["host"] and len(asked["X-Amz-Signature"][0]) == 64
        assert "its-own" not in r.headers["location"]


def test_another_fleets_car_sees_nothing_of_it(world):
    a = world.lamp()
    assert world.names("car-o") == [] and world.get(link(a), "car-o").status_code == 404
    b = world.lamp(fleet="other", version="2.0.0")
    assert world.names("car-o") == [("lamp", "2.0.0", "released")] and world.names("car-1") == [("lamp", "1.0.0", "released")]
    assert world.get(link(b), "car-1").status_code == 404 and world.get(link(b), "car-o").status_code == 302


def test_a_trial_is_for_the_units_named(world):
    a = world.lamp(state="trial", units=["car-1"])
    assert world.names("car-1") == [("lamp", "1.0.0", "trial")] and world.get(link(a), "car-1").status_code == 302
    assert world.names("car-2") == [] and world.get(link(a), "car-2").status_code == 404
    assert "car-1" not in world.get("/depot/v1/catalog?kind=plugin", "car-1").text
    world.set(a, "trial", units=["car-2"])                      # and at the next request it is another's
    assert world.names("car-1") == [] and world.names("car-2") == [("lamp", "1.0.0", "trial")]


def test_what_is_stored_or_withdrawn_is_offered_to_nobody(world):
    a = world.lamp(state=None)
    assert world.names() == [] and world.get(link(a)).status_code == 404
    world.set(a, "released")
    assert world.get(link(a)).status_code == 302
    world.set(a, "withdrawn")
    assert world.names() == [] and world.get(link(a)).status_code == 404
    # to be taken out: that is said, and still it is not to be had
    world.set(a, "withdrawn", remove=True)
    [said] = world.get("/depot/v1/catalog?kind=plugin").json()["assets"]
    assert (said["state"], said["remove"]) == ("withdrawn", True) and world.get(link(a)).status_code == 404
    assert world.get("/depot/v1/catalog?kind=plugin", "car-o").json()["assets"] == []


def test_a_revoked_unit_is_out_at_its_next_request(world):
    a = world.lamp()
    assert world.get("/depot/v1/catalog?kind=plugin", "car-gone").status_code == 403
    assert world.get(link(a), "car-2").status_code == 302
    next(u for u in world.auth.units if u["unit"] == "car-2")["state"] = "revoked"
    for where in ("/depot/v1/catalog?kind=plugin", link(a)):
        r = world.get(where, "car-2")
        assert r.status_code == 403 and "no active unit" in r.json()["detail"] and "car-2" not in r.text
    assert world.get("/depot/v1/catalog?kind=plugin", "stranger").status_code == 403           # accepted by Mender, in no register


def test_only_the_cars_own_token_says_who_asks(world):
    a = world.lamp()
    good = token("id-car-1")
    world.auth.tokens[token("id-car-1", exp=1)] = 403                    # deviceauth's word for one that has run out
    world.auth.tokens[token("id-car-1", **{"mender.device": False})] = 200     # (it takes none such; if it ever did)
    world.auth.tokens[token("../id-car-1")] = 200
    for auth in (None, "", "Bearer", f"Basic {good}", good, f"Bearer {good} ", f"Bearer {good}\t{good}", "Bearer a.b", f"Bearer {token('id-nobody')}",
                 f"Bearer {token('id-car-1', forged=1)}", f"Bearer {token('id-car-1', exp=1)}",
                 f"Bearer {token('id-car-1', **{'mender.device': False})}", f"Bearer {token('../id-car-1')}", "Bearer " + "a" * 9000 + ".b.c"):
        for where in ("/depot/v1/catalog?kind=plugin", link(a)):
            r = world.http.get(where, headers={"X-GS-Fleet": "main", "X-Unit": "car-1", **({"Authorization": auth} if auth is not None else {})})
            assert r.status_code == 401, (auth, r.status_code)
    for d in ({"status": "rejected"}, {"status": "pending"}):
        world.auth.devices["id-car-1"] |= d
        assert world.get(link(a)).status_code == 401
    del world.auth.devices["id-car-1"]
    assert world.get(link(a)).status_code == 401
    world.auth.devices["id-car-1"] = {"id": "id-car-1", "identity_data": {"mac": "car-1"}, "status": "accepted"}
    assert world.get(link(a)).status_code == 403


@pytest.mark.parametrize("who", ["verify", "devices", "register"])
@pytest.mark.parametrize("how", ["", "!", "?"])
def test_when_one_of_the_three_does_not_answer_nobody_is_served(world, who, how):
    if (who, how) == ("verify", "?"):
        pytest.skip("its answer has no words, only a status")
    a = world.lamp()
    world.auth.away.add(how + who)
    for where in ("/depot/v1/catalog?kind=plugin", link(a)):
        r = world.get(where)
        assert r.status_code == 503 and "assets" not in r.json() and "location" not in r.headers
    world.auth.away.clear()
    assert world.names() == [("lamp", "1.0.0", "released")]


def test_every_request_asks_all_three_again(world):
    world.lamp()
    world.names()
    world.auth.asked.clear()
    world.names()
    world.names()
    assert world.auth.asked == ["verify", "devices", "register"] * 2


def test_the_store_away_is_said(world):
    a = world.lamp()
    world.names()
    world.store.away = True
    assert world.get("/depot/v1/catalog?kind=plugin").status_code == 503 and world.get(link(a)).status_code == 503
    assert world.http.get("/depot/healthz").json() == {"ok": True}


def test_an_assets_words_are_read_again_only_when_they_changed_and_a_long_list_is_read_whole(world):
    for n in range(4):
        world.lamp(name=f"lamp-{n}")
    world.store.page = 3
    assert [n for n, _, _ in world.names()] == [f"lamp-{n}" for n in range(4)]
    world.store.asked.clear()
    assert len(world.names()) == 4 and not [k for _, k in world.store.asked if k.endswith("asset.json")]


@pytest.mark.parametrize("where", ["plugin/lamp/1.0.0/x86_64/asset.json", "plugin/lamp/1.0.0/x86_64/other.mender", "plugin/lamp/1.0.0/aarch64/FILE",
                                   "plugin/%2e%2e/%2e%2e/x86_64/FILE", "plugin/..%2f..%2fother%2fplugin%2flamp/2.0.0/x86_64/FILE", "plugin/lamp/1.0.0/x86_64/..%2fasset.json",
                                   "plugin/lamp/1.0.0/x86_64/FILE%00", "plugin/lamp/1.0.0/x86_64/%2e%2e", "plugin/lamp/1.0.0%0a/x86_64/FILE"])
def test_path_tricks_get_no_link(world, where):
    a = world.lamp()
    world.lamp(fleet="other", version="2.0.0")
    world.store.asked.clear()
    r = world.get("/depot/v1/file/" + where.replace("FILE", a["signed"]["file"]))
    assert r.status_code == 404 and "location" not in r.headers
    assert not [k for _, k in world.store.asked if ".." in k or not k.startswith("theia-depot/main/")]


@pytest.mark.parametrize("kind", ["", "?kind=", "?kind=../other", "?kind=plugin/lamp", "?kind=PLUGIN"])
def test_a_kind_is_a_word(world, kind):
    world.store.asked.clear()
    assert world.get("/depot/v1/catalog" + kind).status_code == 422 and world.store.asked == []


def test_nothing_written_joins_a_car_with_what_it_took(world, caplog):
    from gs_depot import app as depot_app
    a = world.lamp()
    with caplog.at_level(logging.DEBUG):
        world.names()
        assert world.get(link(a)).status_code == 302 and world.get(link(a), "car-2").status_code == 302
        ours = lambda: [r.getMessage() for r in caplog.records if not r.name.startswith("httpx")]  # noqa: E731
        assert not [m for m in ours() if "lamp" in m]
        depot_app.say_the_counts()
        depot_app.say_the_counts()
    said = [m for m in ours() if m.startswith("links given")]
    assert said == [f"links given since the last count: main/{path(a)}/{a['signed']['file']} 2"]
    assert not [m for m in ours() if "car-1" in m or "car-2" in m or "id-car" in m]


@pytest.mark.parametrize("missing", ["S3_SECRET_KEY", "S3_ACCESS_KEY", "GS_DEPOT_PUBLIC"])
def test_it_does_not_start_without_its_key_or_the_stations_name(monkeypatch, missing):
    from gs_depot.store import Store as Depot
    env = {"S3_ACCESS_KEY": "a", "S3_SECRET_KEY": "b", "GS_DEPOT_PUBLIC": "https://station.example"}
    Depot(env)
    with pytest.raises(RuntimeError):
        Depot({**env, missing: ""})
