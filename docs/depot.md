# The depot: plugins and maps for a fleet's cars

For whoever publishes a plugin or a map, for a fleet's operator, and for whoever writes the part of a car that asks.
Installing it: the ground station's `docs/INSTALL-FLEET-HOST.md`, "The depot".

## What it holds

An **asset** has a kind (`plugin`, `map`), a name, a version, a machine (`x86_64`, `aarch64`, or `any` for what is files
alone) and belongs to ONE fleet. The same build in two fleets is two assets, each with its own signature and state.

| kind | the signed file | with it |
|---|---|---|
| `plugin` | the plugin's package, `ivx-plugin-NAME-VERSION` | nothing |
| `map` | a small file, `maps-<date's digits>-NAME`, that names ONE package with its size and SHA-256. `NAME` is the region, or the region and `-search` for its search | that package (the "blob") |

It is in one of four **states**:

| state | who is offered it |
|---|---|
| `stored` | nobody: every asset begins so |
| `trial` | the units that are named |
| `released` | every active unit of the fleet |
| `withdrawn` | nobody. With `remove`, the cars that a person added it to take it out again |

What is stored does not change. Another build is another version. A version that is not above the highest one stored of that
name and machine is refused, unless it is meant (`--older`). A version that was deleted is not remembered here; that a car
does not go back, the car sees to itself: it remembers the highest version it had.

## To publish

`tools/asset.py` needs a checkout of the ground station's repository beside this one (or `GROUND_STATION_DIR`), and:

- to have a file signed: a person with the role `release`, or a development fleet's build tool, as that repository's
  `tools/release-sign.py` says (`THEIA_PERSON`, `THEIA_FLEET`, `MENDER_ARTIFACT`);
- to store it and set its state: an operator's certificate of the fleet (`tools/operator-cert.sh` there) and `GS_API`, the
  page's address; or, at the station's own host, the host's key.

```sh
export GS_API=https://<the page>:8088 THEIA_FLEET=<fleet> THEIA_PERSON=<your name>

# a plugin, for two test units; then for the fleet
tools/asset.py publish ivx-plugin-lamp-1.2.0.x86_64.mender --source <repository>@<commit> --trial bench-01,vm-01
tools/asset.py state plugin lamp 1.2.0 x86_64 released

# a map: the small file, and the package that it names
tools/asset.py publish maps-20261224-atlantis.mender --blob atlantis-2026-12-24.ivxmap --release

tools/asset.py list
tools/asset.py state plugin lamp 1.2.0 x86_64 withdrawn            # nobody is offered it any more; cars keep theirs
tools/asset.py state plugin lamp 1.2.0 x86_64 withdrawn --remove   # and the cars that added it take it out
tools/asset.py delete plugin lamp 1.2.0 x86_64                     # only what is stored or withdrawn
```
`publish` may be run again: what is stored already is not signed or stored a second time, only its state is set.
`--source` is a plugin's duty: from which commit it was built (in a GitHub workflow it is known).
What a car shows of a plugin before it loads it (title, description, picture) is read from the package's `plugin.yaml`; that
needs `rpm2cpio`, `cpio` and PyYAML, or else `--about FILE.json`.

A map's small file is `maps.json` in an update file of the type `ivx-maps`:

    {"schema": 2, "maps": [{"region", "name", "version", "size", "unpacked", "sha256", "file", "attribution"}], "searches": []}

or the same with one entry in `searches`, which also has `fits`. One entry in all. `tools/asset.py map maps.json -o FOLDER`
makes such files, unsigned, out of a list of many.

### The station's API

What the command calls; an operator's certificate at the page, or the host's key at the host.

| | |
|---|---|
| `GET /api/assets[?kind=]` | the fleet's assets, with states, units and history |
| `POST /api/assets` | a form: `about` (JSON: kind, name, version, machine, about, source, and `older` when meant), `signed`, `blob`. 201: stored; 200: these bytes were stored already; 409: this version with other bytes, or one that is not above the highest; 422: not what it says it is, or not signed by this fleet; 413: more than 4 GiB; 507: no room |
| `POST /api/assets/KIND/NAME/VERSION/MACHINE/state` | `{"state": "trial" or "released" or "withdrawn", "units": [..], "remove": false}` |
| `DELETE /api/assets/KIND/NAME/VERSION/MACHINE` | |

The station checks before it stores: the signature, by the fleet's release key or its spare, in a development fleet too;
every part of the file against what was signed; that name, version and machine are the signed file's own; the blob's size
and checksum. The sizes and checksums in the depot are its own count.

## What a car asks

Behind the station's gateway, at the update server's address, with the car's own token of the update server
(`Authorization: Bearer ...`). Nothing else in a request says who asks.

**`GET /depot/v1/catalog?kind=map`** — what this car is offered:

```json
{"schema": 1, "kind": "map", "assets": [
  {"schema": 1, "fleet": "acme", "kind": "map", "name": "atlantis", "version": "2026-12-24", "machine": "any",
   "about": {"part": "map", "region": "atlantis", "name": "Atlantis", "unpacked": 989522109, "attribution": "..."},
   "source": null,
   "signed": {"file": "maps-20261224-atlantis.mender", "artifact": "maps-20261224-atlantis", "size": 10240,
              "sha256": "...", "manifest_sha256": "..."},
   "blob": {"file": "atlantis-2026-12-24.ivxmap", "size": 698071002, "sha256": "..."},
   "state": "released", "remove": false, "stored_at": "2026-12-30T06:37:45+00:00"}]}
```
A plugin has `"blob": null`, its `source`, and in `about`: `description`, `category`, `removable`, `needs`, `services`, and
where it has them `title`, `preinstalled`, `avatar` (a WebP, base64), `keys`, and for one machine `interface` and `qt`.

**`GET /depot/v1/file/KIND/NAME/VERSION/MACHINE/FILE`** — `FILE` is `signed.file` or `blob.file` of the catalogue:

    HTTP/2 302
    location: https://<the gateway>/theia-depot/acme/map/atlantis/2026-12-24/any/atlantis-2026-12-24.ivxmap?X-Amz-Algorithm=...
    cache-control: no-store

The link is good for ten minutes, for one file, at the gateway's own name. It takes ranges: a load that broke goes on with
`Range: bytes=<what is there>-` (206), with a new link when the old one has run out (403). Follow it WITHOUT the token.

| answer | what it means for the car |
|---|---|
| 401 | the token has run out or is no longer taken: ask the update client for a new one |
| 403 | the unit is not an active unit of a fleet |
| 404 | this car is not offered that file (the same answer whether it exists or not) |
| 422 | `kind` is missing or no word |
| 503 | the station cannot tell just now; ask later |

What a car must keep to:

- **The answer is no proof.** What the car installs, it checks by the signature on the file, with the keys it already has;
  name, version, machine and what it needs, it reads from the signed file and not from the catalogue.
- **Missing means nothing.** What is not in an answer is not to be taken out. Only an entry with `"state": "withdrawn"` and
  `"remove": true` says so (it is in the catalogue, and its files are not to be had), and it speaks of its own version. A car
  leaves alone what it was not given by a person, or what is `"removable": false`.
- A kind, a field of `about` or a state that a car does not know is passed over.

## What it could do in wrong hands

`gs-depot` is what cars reach, so it holds little: no key of a fleet, no token of the update server, and a key to the store
that reads the depot's files and nothing else. Whoever broke into it could hide things, offer an older signed version, and
learn which car asks for what. They could not make a car take what the fleet did not sign, nor change what is stored. They would
also stand on the station's inner networks, where some services trust whoever can reach them (parts of the update server) and
the signer listens (it signs nothing without a listed person's or tool's own signature). So it is a service to keep up to date,
and its network is no wall.

## What the station learns

Which car asks, at the moment it asks. The depot writes no line that joins a unit with an asset: once an hour its log has
how many links were given for each file. The gateway writes no access line for the depot's two addresses (labels in the
ground station's compose file, not a setting of the gateway).

Which car asks is decided anew at each request, and nothing of it is kept: a unit that is revoked, or that the update server
no longer accepts, is out at its next request. A link it got before goes on to the end of its ten minutes.
