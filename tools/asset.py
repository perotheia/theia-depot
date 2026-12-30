#!/usr/bin/env python3
"""tools/asset.py — the depot: what a fleet's cars are offered besides their software (docs/depot.md).

    tools/asset.py publish FILE.mender [--blob FILE] [--trial UNIT,... | --release] [--source REPOSITORY@COMMIT]
                                       [--about FILE.json] [--older]
        have it signed (when it is not yet), store it, and say who is offered it.
        FILE: a plugin's package as market/release.py makes it, or a map's small signed file (below), whose package goes with
        --blob. Without --trial or --release it is stored, and offered to nobody. A file that is stored already is not
        signed or stored again: only its state is set. --source: from which commit it was built (a plugin must say it;
        in a GitHub workflow it is known). --about: what the depot shows of a plugin, when it is not to be read from the
        package here (that needs rpm2cpio, cpio and PyYAML). --older: an older version than the highest one is meant.
    tools/asset.py map LIST -o FOLDER
        LIST, the list of maps until now (maps.json, or maps.mender) -> for each map and each search in it one small file
        FOLDER/maps-<date>-<name>.mender, NOT SIGNED: `publish` has it signed. Needs mender-artifact (or MENDER_ARTIFACT).
    tools/asset.py list [--kind KIND]
    tools/asset.py state KIND NAME VERSION MACHINE trial|released|withdrawn [--units UNIT,...] [--remove]
        --remove, with withdrawn: the cars that a person added it to take it out again.
    tools/asset.py delete KIND NAME VERSION MACHINE
        only one that is stored or withdrawn.

It needs a checkout of the ground station's repository beside this one (or GROUND_STATION_DIR), for all but `map`: its
tools/gs.py has the station's two doors (the page with an operator's certificate, or the host's door with the host's key),
its tools/release-sign.py the signing, and what each of them asks for in the environment (GS_API, THEIA_PERSON, THEIA_FLEET,
...) is said there. At the host's door THEIA_FLEET names the fleet; without it, the station's first.

WITHOUT AN OPERATOR'S CERTIFICATE, at the page, `publish` and `state` are proved by a deed signed with the SSH key of who holds
the role release (THEIA_PERSON, THEIA_SSH_KEY; the page's CA in THEIA_GS_CA): a person, or a development fleet's build tool, which
may store and set `trial`, no more. `list`, `delete`, `--remove` and what a tool may not ask for an operator.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import importlib.util
import io
import json
import os
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[1]

PLUGINS = "./usr/share/ivx/plugins/"
# The keys under `system` of a plugin.yaml that every car reads; another one is named, for a car that may not know it.
OLDEST_SYSTEM_KEYS = {"services", "folders", "memory_mb"}


def die(msg: str) -> None:
    raise SystemExit(f"asset: {msg}")


def _load(file: Path):
    spec = importlib.util.spec_from_file_location(file.stem.replace("-", "_"), file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


form = _load(REPO / "gs_depot" / "form.py")         # by its place: the service itself need not be installed here


def station_tool(name: str):
    folder = Path(os.environ.get("GROUND_STATION_DIR") or REPO.parent / "ground-station") / "tools"
    if not (folder / name).is_file():
        die(f"{folder / name} is not there: this needs a checkout of the ground station's repository (GROUND_STATION_DIR)")
    if str(folder) not in sys.path:
        sys.path.append(str(folder))        # release-sign.py has gs.py beside it
    return _load(folder / name)


def fleet() -> str:
    d = Path(os.environ.get("THEIA_FLEET_DIR") or Path.home() / ".config" / "theia-fleet")
    return os.environ.get("THEIA_FLEET") or ((d / "fleet").read_text().strip() if (d / "fleet").is_file() else "")


class Update:
    """An update file, signed or not: what it says of itself."""

    def __init__(self, path: Path):
        try:
            with tarfile.open(path, "r:") as t:
                self.signed = "manifest.sig" in t.getnames()
                self.manifest = hashlib.sha256(t.extractfile("manifest").read()).hexdigest()
                with tarfile.open(fileobj=t.extractfile("header.tar.gz"), mode="r:gz") as h:
                    said = {m.name: json.loads(h.extractfile(m).read() or b"null") for m in h if m.isfile() and "scripts" not in m.name}
                with tarfile.open(fileobj=t.extractfile("data/0000.tar.gz"), mode="r:gz") as p:
                    self.files = {m.name: p.extractfile(m).read() for m in p if m.isfile()}
            self.type = said["headers/0000/type-info"]["type"]
            self.meta = said.get("headers/0000/meta-data") or {}
        except (tarfile.TarError, OSError, EOFError, KeyError, ValueError, AttributeError, TypeError) as e:
            die(f"{path} is no update file that can be read ({type(e).__name__}: {e})")


def of_plugin(u: Update, about: Path | None) -> dict:
    first = u.files.get("bundle", b"").decode(errors="replace").split("\n")[0].split(" ")
    if len(first) != 3 or first[0] != "plugin":
        die("the package has no list (bundle) that begins with its plugin's name and version")
    return {"kind": "plugin", "name": first[1], "version": first[2], "machine": u.meta.get("machine"),
            "about": json.loads(about.read_text()) if about else words_of(u, first[1])}


def words_of(u: Update, name: str) -> dict:
    """What the depot shows of a plugin, out of its package's plugin.yaml: the same words as market/release.py lists."""
    try:
        import yaml
    except ImportError:
        die("PyYAML is not here, to read the package's plugin.yaml: give its words with --about")

    def out_of(what: str) -> list[bytes]:
        found = []
        for file, data in u.files.items():
            if file.endswith(".rpm"):
                with tempfile.TemporaryDirectory() as d:
                    (Path(d) / "p.rpm").write_bytes(data)
                    cpio = subprocess.run(["rpm2cpio", f"{d}/p.rpm"], capture_output=True, check=True).stdout
                got = subprocess.run(["cpio", "-i", "--quiet", "--to-stdout", f"{PLUGINS}{name}/{what}"], input=cpio, capture_output=True, check=True)
                found += [got.stdout] if got.stdout else []
        return found
    try:
        its = out_of("plugin.yaml")
        if len(its) != 1:
            die(f"{len(its)} of its packages have a plugin.yaml of {name}: one has it")
        its = yaml.safe_load(its[0])
        picture = out_of("avatar.webp") if "avatar" in its else []
    except (FileNotFoundError, subprocess.CalledProcessError) as e:
        die(f"the package cannot be opened here ({e}): give its words with --about")
    system = its.get("system") or {}
    about = {"category": its.get("category", "skills"), "description": its.get("description", ""),
             "preinstalled": its.get("preinstalled", False), "removable": its.get("removable", True),
             "needs": its.get("needs", []), "services": [s["name"] for s in system.get("services", [])]}
    if title := (its.get("view") or {}).get("title"):
        about["title"] = title
    if picture:
        about["avatar"] = base64.b64encode(picture[0]).decode()
    if keys := sorted("system." + k for k in system if k not in OLDEST_SYSTEM_KEYS):
        about["keys"] = keys
    return about | {k: u.meta[k] for k in ("interface", "qt") if k in u.meta}


def of_map(u: Update, _about: Path | None) -> dict:
    try:
        name, about, entry = form.map_about(u.files.get("maps.json", b""))
    except form.Wrong as e:
        die(f"{e} (`asset.py map` makes the small files out of a list)")
    return {"kind": "map", "name": name, "version": entry["version"], "machine": "any", "about": about}


READ = {"ivx-plugin": of_plugin, "ivx-maps": of_map}


class Station:
    """By an operator's certificate at the page, or by the host's key at the host."""

    def __init__(self, api: str | None):
        self.gs = station_tool("gs.py")._client(argparse.Namespace(api=api))
        self.fleet, self.base, self.tls = fleet(), self.gs.base, self.gs.tls

    def store(self, asset: dict, files: dict[str, Path], to: str, units: list[str]) -> dict:
        got = self.send("/api/assets", json.dumps(asset), files, {
            **({"X-GS-Fleet": self.fleet} if self.fleet else {}), **({"X-GS-Key": self.gs.key} if self.gs.key else {})})
        return self.set(form.place(asset), to, units) if to != "stored" else got

    def set(self, where: str, to: str, units: list[str], remove: bool = False) -> dict:
        return self.ask("POST", f"/{where}/state", {"state": to, "units": units, "remove": remove})

    def ask(self, method: str, path: str, body: dict | None = None) -> dict:
        return self.gs._req(method, "/assets" + path, body, fleet=self.fleet)

    def send(self, path: str, about: str, files: dict[str, Path], headers: dict[str, str]) -> dict:
        """The form, sent as it is read: a map of 700 MB is never whole in memory."""
        edge = "asset-" + secrets.token_hex(16)
        parts = [(f'--{edge}\r\nContent-Disposition: form-data; name="about"\r\n\r\n'.encode(), io.BytesIO(about.encode()))] if files else []
        parts += [(f'--{edge}\r\nContent-Disposition: form-data; name="{field}"; filename="{field}"\r\n'
                   "Content-Type: application/octet-stream\r\n\r\n".encode(), open(path, "rb")) for field, path in files.items()]
        end = f"--{edge}--\r\n".encode() if files else b""
        size = sum(len(head) + f.seek(0, 2) + 2 for head, f in parts) + len(end)
        to = urlsplit(self.base)
        c = (http.client.HTTPSConnection(to.netloc, context=self.tls, timeout=900) if self.tls
             else http.client.HTTPConnection(to.netloc, timeout=900))
        try:
            c.putrequest("POST", to.path + path)
            for k, v in {"Content-Type": f"multipart/form-data; boundary={edge}", "Content-Length": str(size), **headers}.items():
                c.putheader(k, v)
            try:
                c.endheaders()
                for head, f in parts:
                    c.send(head)
                    f.seek(0)
                    while piece := f.read(1 << 20):
                        c.send(piece)
                    c.send(b"\r\n")
                c.send(end)
            except (BrokenPipeError, ConnectionResetError):
                pass                    # it has refused before the end: its answer says why
            r = c.getresponse()
            status, body = r.status, r.read()
        except (OSError, http.client.HTTPException) as e:
            die(f"the call to {self.base} broke off ({type(e).__name__}: {e})")
        finally:
            c.close()
            for _, f in parts:
                f.close()
        try:
            said = json.loads(body)
        except ValueError:
            said = {"detail": body.decode(errors="replace")[:200]}
        if status not in (200, 201):
            raise Refused(status, str(said.get("detail")))
        return said


class Refused(SystemExit):
    def __init__(self, status: int, why: str):
        super().__init__(f"asset: refused ({status}): {why}")
        self.status = status


class ByDeed(Station):
    """By a deed signed with the listed key of who holds the role release (the page's /asset-deed/*). It names what is brought by
    its checksum, so it is good for that alone; the station takes it once, within five minutes."""

    def __init__(self, base: str):
        self.sign = station_tool("release-sign.py")
        self.fleet, self.base, self.tls = self.sign.fleet_name(), base.rstrip("/"), self.sign.page_tls()
        self.name = os.environ.get("THEIA_PERSON", "") or die("who signs? THEIA_PERSON=<the name as the fleet owner listed it>")
        print(f"asset: no operator's certificate here: proved by the release key of {self.name}", file=sys.stderr)

    def ask(self, method: str, path: str, body: dict | None = None) -> dict:
        die("this asks for an operator's certificate of the fleet (the ground station's tools/operator-cert.sh)")

    def deed(self, deed: str, asset: dict, to: str, units: list[str], about: str = "", files: dict[str, Path] = {}, **more) -> dict:
        while True:
            text = json.dumps({"purpose": "asset-deed", "fleet": self.fleet, "time": int(time.time()), "nonce": secrets.token_urlsafe(24),
                               "name": self.name, "deed": deed, "place": form.place(asset),
                               "artifact": form.KINDS[asset["kind"]].artifact(asset["name"], asset["version"]), "state": to, "units": units, **more})
            proof = base64.b64encode(json.dumps({"text": text, "signature": self.sign.ssh_sign(text, "asset-deed")}).encode()).decode()
            if len(proof) > 7900:
                die("the deed is too long for one request: name fewer units")
            try:
                return self.send(f"/asset-deed/{deed}", about, files, {"X-GS-Deed": proof})
            except Refused as e:
                if e.status != 429:
                    raise
                print("asset: asked too often; going on in half a minute", file=sys.stderr)
                time.sleep(30)

    def store(self, asset: dict, files: dict[str, Path], to: str, units: list[str]) -> dict:
        about = json.dumps(asset)
        return self.deed("store", asset, to, units, about, files, older=asset.get("older", False),
                         about_sha256=hashlib.sha256(about.encode()).hexdigest(),
                         signed=count(files["signed"]), blob=count(files["blob"]) if "blob" in files else None)

    def set(self, where: str, to: str, units: list[str], remove: bool = False) -> dict:
        if remove:
            self.ask("", "")
        return self.deed("state", dict(zip(form.PLACE, where.split("/"))), to, units)


def count(file: Path) -> dict:
    with file.open("rb") as f:
        return {"size": file.stat().st_size, "sha256": hashlib.file_digest(f, "sha256").hexdigest()}


def station(api: str | None) -> Station:
    """For `publish` and `state`, which a signed deed can do too when there is no operator's certificate here."""
    base = api or os.environ.get("GS_API", "https://localhost:8088")
    d = Path(os.environ.get("THEIA_FLEET_DIR") or Path.home() / ".config" / "theia-fleet")
    certificate = Path(os.environ.get("THEIA_GS_CERT") or d / "operator.crt")
    return ByDeed(base) if base.lower().startswith("https://") and not certificate.is_file() else Station(api)


def split(units: str) -> list[str]:
    return [u.strip() for u in units.split(",") if u.strip()]


def publish(a) -> None:
    u = Update(a.file)
    if u.type not in READ:
        die(f"{a.file} is of the type {u.type!r}: the depot takes {', '.join(READ)}")
    asset = READ[u.type](u, a.about)
    source = a.source or "@".join((os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_SHA", "")))
    repository, _, commit = source.rpartition("@")
    if repository and commit:
        asset["source"] = {"repository": repository, "commit": commit}
    elif form.KINDS[asset["kind"]].source:
        die(f"from which commit is it? --source REPOSITORY@COMMIT (a {asset['kind']} says it)")
    try:
        asset = form.said(asset)
    except form.Wrong as e:
        die(str(e))
    if a.older:
        asset["older"] = True
    door, to, units = station(a.api), "released" if a.release else "trial" if a.trial else "stored", split(a.trial or "")
    if not isinstance(door, ByDeed):            # who can look first need not sign and send what is there already
        had = next((x for x in door.ask("GET", f"?kind={asset['kind']}")["assets"] if form.place(x) == form.place(asset)), None)
        if had and had["signed"]["manifest_sha256"] != u.manifest:
            die(f"{form.place(asset)} is stored in the fleet {had['fleet']} already, and is another: give it a new version")
        if had:
            print(f"asset: {form.place(asset)} is stored in the fleet {had['fleet']} already")
            return say(door.set(form.place(asset), to, units)) if to != "stored" else None
    with tempfile.TemporaryDirectory(prefix="asset-", dir=str(a.file.resolve().parent)) as d:
        signed = a.file
        if not u.signed:
            signed = Path(d) / a.file.name
            have_signed(a.file, signed, door.base)
        say(door.store(asset, {"signed": signed, **({"blob": a.blob} if a.blob else {})}, to, units))


def have_signed(file: Path, out: Path, base: str) -> None:
    while True:
        try:
            station_tool("release-sign.py").main([str(file), "--out", str(out), "--api", base])
            return
        except SystemExit as e:
            if "refused (429)" not in str(e):
                raise
            print("asset: asked too often; going on in half a minute", file=sys.stderr)
            time.sleep(30)


def say(got: dict) -> None:
    print(f"asset: {form.place(got)} is {got['state']} in the fleet {got['fleet']}" + (f" for {', '.join(got['units'])}" if got["units"] else "")
          + (", offered to nobody yet" if got["state"] == "stored" else "") + (", and taken out of the cars" if got["remove"] else ""))


def maps(a) -> None:
    data = a.list.read_bytes()
    if a.list.suffix == ".mender":
        data = Update(a.list).files.get("maps.json", b"")
    try:
        said = json.loads(data)
        entries = [(p, e) for p in ("maps", "searches") for e in said.get(p, [])]
    except (ValueError, AttributeError):
        die(f"{a.list} is no list of maps")
    a.o.mkdir(parents=True, exist_ok=True)
    for part, entry in entries:
        entry = {k: v for k, v in entry.items() if k != "url"}       # where it lay until now: it comes from the depot
        one = json.dumps({"schema": 2, "maps": [], "searches": [], part: [entry]}, ensure_ascii=False, indent=1).encode() + b"\n"
        try:
            name, _, _ = form.map_about(one)
        except form.Wrong as e:
            die(f"{a.list}: {e}")
        artifact = form.KINDS["map"].artifact(name, entry["version"])
        out = a.o / f"{artifact}.mender"
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "maps.json").write_bytes(one)
            tool = os.environ.get("MENDER_ARTIFACT", "mender-artifact")
            try:
                r = subprocess.run([tool, "write", "module-image", "-T", "ivx-maps", "-n", artifact, "-t", "ivx", "-o", str(out),
                                    "-f", f"{d}/maps.json"], capture_output=True, text=True)
            except FileNotFoundError:
                die(f"the update tool is not here ({tool}): set MENDER_ARTIFACT to mender-artifact's path")
            if r.returncode:
                die(f"{tool}: {r.stderr.strip()}")
        print(f"{out}  (its --blob: {entry['file']})")


def show(a) -> None:
    got = Station(a.api).ask("GET", f"?kind={a.kind}" if a.kind else "")
    print(f"# fleet {got['fleet']}: {len(got['assets'])} asset(s)")
    for x in got["assets"]:
        size = x["signed"]["size"] + (x["blob"] or {"size": 0})["size"]
        last = x["history"][-1]
        print(f"  {form.place(x):60} {x['state']:10}{size / 1e6:9.1f} MB  {last['at'][:16]} {last['by']['name'] or last['by']['role']}"
              + (f"  for {', '.join(x['units'])}" if x["units"] else "") + ("  taken out of the cars" if x["remove"] else ""))


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < (3, 11):       # said before anything is signed, not after it
        die(f"Python 3.11 or later, and this is {sys.version.split()[0]}")
    ap = argparse.ArgumentParser(prog="asset.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", help="the ground station (default $GS_API or https://localhost:8088)")
    sub = ap.add_subparsers(required=True)
    p = sub.add_parser("publish")
    p.add_argument("file", type=Path)
    p.add_argument("--blob", type=Path)
    p.add_argument("--about", type=Path)
    p.add_argument("--source", metavar="REPOSITORY@COMMIT")
    p.add_argument("--older", action="store_true")
    to = p.add_mutually_exclusive_group()
    to.add_argument("--trial", metavar="UNIT,...")
    to.add_argument("--release", action="store_true")
    p.set_defaults(do=publish)
    p = sub.add_parser("map")
    p.add_argument("list", type=Path)
    p.add_argument("-o", type=Path, required=True)
    p.set_defaults(do=maps)
    p = sub.add_parser("list")
    p.add_argument("--kind", default="")
    p.set_defaults(do=show)
    p = sub.add_parser("state")
    p.add_argument("place", nargs=4, metavar="KIND NAME VERSION MACHINE")
    p.add_argument("state", choices=["trial", "released", "withdrawn"])
    p.add_argument("--units", default="")
    p.add_argument("--remove", action="store_true")
    p.set_defaults(do=lambda a: say(station(a.api).set("/".join(a.place), a.state, split(a.units), a.remove)))
    p = sub.add_parser("delete")
    p.add_argument("place", nargs=4, metavar="KIND NAME VERSION MACHINE")
    p.set_defaults(do=lambda a: (Station(a.api).ask("DELETE", "/" + "/".join(a.place)), print(f"asset: {'/'.join(a.place)} is deleted")))
    a = ap.parse_args(argv)
    a.do(a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
