"""This repository together with the ground station's own programs: its API (/api/assets), its signer, and gs-depot reading
what the API stored. Files are signed by the pinned update tool. Needs a checkout of the ground station (conftest.py)
with its own tests' helpers and what they need; without it, NOT RUN."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sys

import pytest

from conftest import REPO, STATION

if not (STATION / "api" / "gs_api" / "assetform.py").is_file():
    pytest.skip(f"NOT RUN: no checkout of the ground station (with /api/assets) at {STATION}: set GROUND_STATION_DIR", allow_module_level=True)
for part in ("vault/tests", "api/tests", "api", "vault"):
    sys.path.insert(0, str(STATION / part))
os.environ.setdefault("GS_API_KEY", "test-key")
from update_tool import _update_tool  # noqa: E402
os.environ.setdefault("GS_MENDER_ARTIFACT", _update_tool())
os.environ.setdefault("MENDER_ARTIFACT", os.environ["GS_MENDER_ARTIFACT"])
from assethelp import Store, map_files, plugin, plugin_words  # noqa: E402
from vaulthelp import a_vault  # noqa: E402

LAMP = "plugin/lamp/1.0.0/x86_64"


def test_the_form_of_an_asset_is_the_same_file_in_both():
    here, there = REPO / "gs_depot" / "form.py", STATION / "api" / "gs_api" / "assetform.py"
    assert here.read_bytes() == there.read_bytes(), f"copy {here} to {there}"


def test_an_image_is_looked_into_by_the_same_tool_in_both():
    here, there = (r / "tools" / "image-contents.py" for r in (REPO, STATION))
    assert here.read_bytes() == there.read_bytes(), f"copy {there} to {here}"


@pytest.fixture
def world(tmp_path, monkeypatch):
    from gs_api import settings as conf
    from gs_api.app import create_app
    from gs_api.routers import assets
    from gs_vault import register
    v = a_vault(tmp_path, monkeypatch, fleets=("main", "other"))
    for unit in ("car-1", "car-2"):
        register.enter("main", unit, "enrolled", key_sha256="0" * 64, serial="1", not_after="2027-01-01T00:00:00+00:00")
    s = Store()
    monkeypatch.setattr(assets, "settings", lambda: dataclasses.replace(conf.settings(), s3_endpoint=s.url, s3_access_key="k", s3_secret_key="s"))
    w = type("World", (), {})()
    w.api, w.store, w.vault, w.tmp = create_app(), s, v, tmp_path
    yield w
    s.shutdown()


@pytest.fixture
def tool(world, monkeypatch):
    """The command with the host's key, the API on a loopback port, and rita, who holds the role release in main."""
    import importlib.util
    import socket
    import threading
    import time
    import uvicorn
    from vaulthelp import list_person, ssh_key
    monkeypatch.setenv("HOME", str(world.tmp / "home"))
    _, pub = ssh_key(world.tmp / "home" / ".ssh")
    list_person("main", "rita", pub, roles=("release",))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(world.api, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    for k, v in {"GS_API": f"http://127.0.0.1:{port}", "GS_API_KEY": os.environ["GS_API_KEY"], "THEIA_PERSON": "rita", "THEIA_FLEET": "main",
                 "GROUND_STATION_DIR": str(STATION)}.items():
        monkeypatch.setenv(k, v)
    for k in ("GS_API_KEY_FILE", "THEIA_FLEET_DIR", "THEIA_SSH_KEY", "GITHUB_REPOSITORY", "GITHUB_SHA"):
        monkeypatch.delenv(k, raising=False)
    spec = importlib.util.spec_from_file_location("asset_tool", REPO / "tools" / "asset.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    yield mod.main
    server.should_exit = True


def test_publish_has_it_signed_stores_it_and_sets_the_state(world, tool, capsys):
    words = world.tmp / "about.json"
    words.write_text(json.dumps(plugin_words()["about"]))
    f = plugin(world.tmp)                                                      # not signed
    unsigned = f.read_bytes()
    line = ["publish", str(f), "--about", str(words), "--source", "https://code.example/lamp@" + "c" * 40]
    with pytest.raises(SystemExit, match="from which commit"):
        tool(line[:4])
    assert tool([*line, "--trial", "car-1,car-2"]) == 0
    a = world.store.json(f"main/{LAMP}/asset.json")
    assert (a["state"], a["units"], a["source"]["repository"]) == ("trial", ["car-1", "car-2"], "https://code.example/lamp")
    assert f.read_bytes() == unsigned and list(f.parent.glob("asset-*")) == []         # the file here is left as it was
    # once more, unsigned as it is: neither signed nor stored again (an ECDSA signature would be another one)
    from gs_vault import store
    n = len((world.vault / "main" / "log").read_text().splitlines())
    assert tool([*line, "--release"]) == 0
    assert len((world.vault / "main" / "log").read_text().splitlines()) == n and "stored in the fleet main already" in capsys.readouterr().out
    assert world.store.json(f"main/{LAMP}/asset.json")["state"] == "released"
    other = plugin(world.tmp, payload=b"another\n")
    with pytest.raises(SystemExit, match="is another: give it a new version"):
        tool(["publish", str(other), *line[2:]])
    old = plugin(world.tmp, version="0.9.0")
    with pytest.raises(SystemExit, match="is not above it"):
        tool(["publish", str(old), *line[2:]])
    assert tool(["publish", str(old), *line[2:], "--older"]) == 0
    capsys.readouterr()
    assert tool(["list"]) == 0
    out = capsys.readouterr().out
    assert "plugin/lamp/1.0.0/x86_64" in out and "released" in out and "# fleet main: 2 asset(s)" in out
    assert tool(["state", *LAMP.split("/"), "withdrawn", "--remove"]) == 0 and tool(["delete", *LAMP.split("/")]) == 0
    assert store.fleets() and not any("1.0.0" in k for k in world.store.objects)


@pytest.fixture
def page(world, tool, monkeypatch):
    """The page of the development fleet dev, with TLS, and its door as the ground station's web/fleet-server.conf.in has it: a
    release signature goes to the signer, a deed at the depot to the signer first and then to the API. The command is on a build
    machine: the build tool's SSH key and the fleet's CA, no operator's certificate."""
    import socket
    import threading
    import time
    import uvicorn
    from fastapi.testclient import TestClient
    from gs_vault import register, signer
    from gs_vault.app import app as vault_app
    from vaulthelp import web_cert
    signer.fleet_new("dev", "development")
    register.enter("dev", "car-d", "enrolled", key_sha256="0" * 64, serial="1", not_after="2027-01-01T00:00:00+00:00")
    signer.tool_add("dev", "builder", (world.tmp / "home" / ".ssh" / "id_ed25519.pub").read_text(), ["ivx-plugin-*", "maps-20[0-9]*"])
    tls, vault = web_cert(["localhost"], ["127.0.0.1"], fleet="dev"), TestClient(vault_app)
    world.asked, world.busy = [], []

    async def door(scope, receive, send):
        async def say(status, body):
            await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
        world.asked.append(scope["path"])
        if scope["path"] in world.busy:
            world.busy.remove(scope["path"])
            return await say(429, b'{"detail": "asked too often from this address"}')
        if scope["path"] == "/vault/release-signature":
            body, more = b"", True
            while more:
                m = await receive()
                body, more = body + m.get("body", b""), m.get("more_body", False)
            r = vault.post("/v1/release-signature", content=body, headers={"X-GS-Fleet": "dev", "Content-Type": "application/json"})
            return await say(r.status_code, r.content)
        if scope["path"] not in ("/asset-deed/store", "/asset-deed/state"):
            return await say(403, b'{"detail": "a certificate with the role operator"}')
        deed = dict(scope["headers"]).get(b"x-gs-deed", b"")
        r = vault.post("/v1/asset-deed", headers={"X-GS-Fleet": "dev", "X-GS-Deed": deed.decode()})
        if r.status_code != 204:
            return await say(403, r.content)
        heads = [h for h in scope["headers"] if not h[0].startswith(b"x-gs-")] + [(b"x-gs-deed", deed), (b"x-gs-door", b"page")]
        heads += [(b"x-gs-key", os.environ["STATION_KEY"].encode())] + [(k.encode(), r.headers[k].encode()) for k in ("x-gs-fleet", "x-gs-caller", "x-gs-role")]
        path = "/api" + scope["path"]
        await world.api({**scope, "path": path, "raw_path": path.encode(), "headers": heads}, receive, send)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(door, host="127.0.0.1", port=port, log_level="error", lifespan="off",
                                           ssl_certfile=str(tls / "web.crt"), ssl_keyfile=str(tls / "web.key")))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    for k, v in {"STATION_KEY": os.environ["GS_API_KEY"], "GS_API": f"https://localhost:{port}", "THEIA_PERSON": "builder", "THEIA_FLEET": "dev",
                 "THEIA_GS_CA": str(tls / "ca.crt"), "THEIA_FLEET_DIR": str(world.tmp / "none")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GS_API_KEY")
    yield tool
    server.should_exit = True


def test_a_build_tool_publishes_with_its_ssh_key_alone(world, page, capsys):
    words = world.tmp / "about.json"
    words.write_text(json.dumps(plugin_words()["about"]))
    line = [str(plugin(world.tmp)), "--about", str(words), "--source", "https://code.example/lamp@" + "c" * 40]
    assert page(["publish", *line, "--trial", "car-d"]) == 0
    a = world.store.json(f"dev/{LAMP}/asset.json")
    assert (a["state"], a["units"], a["history"][-1]["by"]) == ("trial", ["car-d"], {"name": "builder", "role": "tool"})
    assert world.asked == ["/vault/release-signature", "/asset-deed/store"] and "is trial in the fleet dev for car-d" in capsys.readouterr().out
    before = dict(world.store.objects)
    assert page(["publish", *line, "--trial", "car-d"]) == 0 and world.store.objects == before                      # the job is run again
    with pytest.raises(SystemExit, match="with other bytes"):
        page(["publish", str(plugin(world.tmp, payload=b"another\n")), *line[1:]])
    with pytest.raises(SystemExit, match="a build tool may store an asset as stored or trial"):
        page(["publish", *line, "--release"])
    with pytest.raises(SystemExit, match="a build tool may set an asset to trial"):
        page(["state", *LAMP.split("/"), "withdrawn"])
    with pytest.raises(SystemExit, match="operator's certificate"):
        page(["state", *LAMP.split("/"), "withdrawn", "--remove"])
    assert page(["state", *LAMP.split("/"), "trial", "--units", "car-d"]) == 0
    signed, blob, _ = map_files(world.tmp)
    (world.tmp / "b").write_bytes(blob)
    assert page(["publish", str(signed), "--blob", str(world.tmp / "b"), "--source", "https://code.example/maps@" + "d" * 40]) == 0
    m = world.store.json("dev/map/atlantis/2026-12-24/any/asset.json")
    assert m["state"] == "stored" and m["blob"]["sha256"] == hashlib.sha256(blob).hexdigest()


def test_a_page_that_is_asked_too_often_is_asked_again(world, page, monkeypatch):
    import time
    waited = []
    monkeypatch.setattr(time, "sleep", lambda s, real=time.sleep: waited.append(s) if s == 30 else real(s))
    words = world.tmp / "about.json"
    words.write_text(json.dumps(plugin_words()["about"]))
    world.busy = ["/vault/release-signature", "/asset-deed/store"]
    assert page(["publish", str(plugin(world.tmp)), "--about", str(words), "--source", "https://code.example/lamp@" + "c" * 40]) == 0
    assert waited == [30, 30] and world.store.json(f"dev/{LAMP}/asset.json")["state"] == "stored"


def test_todays_list_of_maps_becomes_one_small_file_for_each_and_is_published(world, tool, capsys):
    _, blob, _ = map_files(world.tmp)
    _, found, _ = map_files(world.tmp, version="2026-12-28", search=True, blob=b"names " * 500)
    entry = lambda f, blob, **k: {"region": "atlantis", "name": "Atlantis", "size": len(blob), "unpacked": 9000,  # noqa: E731
                                  "sha256": __import__("hashlib").sha256(blob).hexdigest(), "file": f, "attribution": "invented", **k}
    listed = {"schema": 1, "number": 2, "valid_until": "2027-12-29", "hosts": [],
              "maps": [entry("atlantis-2026-12-24.ivxmap", blob, version="2026-12-24", url="https://files.example/a")],
              "searches": [entry("atlantis-search-2026-12-28.ivxmap", found, version="2026-12-28", fits=["2026-12-24"])]}
    (world.tmp / "maps.json").write_text(json.dumps(listed))
    (world.tmp / "a").write_bytes(blob)
    (world.tmp / "s").write_bytes(found)
    assert tool(["map", str(world.tmp / "maps.json"), "-o", str(world.tmp / "out")]) == 0
    files = sorted(p.name for p in (world.tmp / "out").iterdir())
    assert files == ["maps-20261224-atlantis.mender", "maps-20261228-atlantis-search.mender"]
    with pytest.raises(SystemExit, match="did not come with it"):
        tool(["publish", str(world.tmp / "out" / files[0])])
    assert tool(["publish", str(world.tmp / "out" / files[0]), "--blob", str(world.tmp / "a"), "--release"]) == 0
    assert tool(["publish", str(world.tmp / "out" / files[1]), "--blob", str(world.tmp / "s")]) == 0
    a = world.store.json("main/map/atlantis/2026-12-24/any/asset.json")
    assert a["state"] == "released" and a["about"] == {"part": "map", "region": "atlantis", "name": "Atlantis", "unpacked": 9000, "attribution": "invented"}
    assert world.store.objects["theia-depot/main/map/atlantis-search/2026-12-28/any/atlantis-search-2026-12-28.ivxmap"] == found


def test_the_command_reads_a_plugins_words_out_of_its_package(world, tool):
    """A package as they are made: an .rpm with the plugin.yaml in it. Needs rpmbuild; without it, NOT RUN."""
    import base64
    import shutil
    import subprocess
    if not all(shutil.which(x) for x in ("rpmbuild", "rpm2cpio", "cpio")):
        pytest.skip("NOT RUN: needs rpmbuild, rpm2cpio and cpio")
    top = world.tmp / "rpm"
    src = top / "src"
    src.mkdir(parents=True)
    picture = b"RIFF\x40\x00\x00\x00WEBPVP8 " + bytes(48)
    (src / "avatar.webp").write_bytes(picture)
    (src / "plugin.yaml").write_text("name: lamp\nversion: 1.0.0\ndescription: a lamp to read by\ncategory: services/light\navatar: avatar.webp\n"
                                     "needs: [ivx-view/2]\nview: {title: Lamp}\nsystem: {services: [{name: light}], address_families: [netlink]}\n")
    (top / "p.spec").write_text("Name: lamp\nVersion: 1.0.0\nRelease: 1\nSummary: x\nLicense: x\nBuildArch: noarch\n%description\nx\n%install\n"
                                f"mkdir -p %{{buildroot}}/usr/share/ivx/plugins/lamp\ncp {src}/* %{{buildroot}}/usr/share/ivx/plugins/lamp\n"
                                "%files\n/usr/share/ivx/plugins/lamp\n")
    r = subprocess.run(["rpmbuild", "-bb", "--define", f"_topdir {top}", str(top / "p.spec")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    [rpm] = top.rglob("lamp-*.rpm")
    f = plugin(world.tmp, payload=rpm.read_bytes())
    assert tool(["publish", str(f), "--source", "https://code.example/lamp@" + "c" * 40]) == 0
    assert world.store.json(f"main/{LAMP}/asset.json")["about"] == {
        "title": "Lamp", "description": "a lamp to read by", "category": "services/light", "removable": True, "preinstalled": False,
        "avatar": base64.b64encode(picture).decode(), "needs": ["ivx-view/2"], "services": ["light"], "keys": ["system.address_families"],
        "interface": "0123456789abcdef", "qt": "6.12.0"}


def test_what_the_station_stored_a_car_is_offered(world, tool, monkeypatch):
    """The API writes, gs-depot reads: the catalogue is the API's own words, and the link names the file that lies there."""
    from urllib.parse import urlsplit
    from fastapi.testclient import TestClient
    from gs_api import vault_client
    from gs_depot import app as depot_app, who
    from test_depot import token
    signed, blob, _ = map_files(world.tmp)
    (world.tmp / "b").write_bytes(blob)
    assert tool(["publish", str(signed), "--blob", str(world.tmp / "b"), "--trial", "car-1"]) == 0

    def answers(url, headers=None):
        if url.endswith("/tokens/verify"):
            return 200, b""
        if "/devices?" in url:
            unit = url.rsplit("id-", 1)[1]
            return 200, json.dumps([{"id": f"id-{unit}", "identity_data": {"device_id": unit}, "status": "accepted"}]).encode()
        status, said = vault_client.transport("GET", "/v1/units")          # the signer's own register
        return status, json.dumps(said).encode()
    monkeypatch.setattr(who, "transport", answers)
    for k, v in {"S3_ENDPOINT": world.store.url, "S3_ACCESS_KEY": "d", "S3_SECRET_KEY": "s", "GS_DEPOT_PUBLIC": "https://station.example"}.items():
        monkeypatch.setenv(k, v)
    with TestClient(depot_app.app, follow_redirects=False) as c:
        ask = lambda unit, where: c.get(where, headers={"Authorization": f"Bearer {token(f'id-{unit}')}"})  # noqa: E731
        assert ask("car-2", "/depot/v1/catalog?kind=map").json()["assets"] == []
        [a] = ask("car-1", "/depot/v1/catalog?kind=map").json()["assets"]
        r = ask("car-1", f"/depot/v1/file/map/atlantis/2026-12-24/any/{a['blob']['file']}")
        assert r.status_code == 302 and world.store.objects[urlsplit(r.headers["location"]).path.lstrip("/")] == blob
