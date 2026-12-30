# theia-depot

A ground station's store of what its cars take besides their software: plugins, maps, later other kinds.

Software is SENT to a car, by the update server. An asset here is OFFERED: a car asks the depot of its own station, as
itself, and gets what its fleet offers it; a person in the car takes it or not. Whose a thing is, says the signature on the
thing itself, by the fleet's release key; what is offered, says the station. There is no signed list that runs out.

- [docs/depot.md](docs/depot.md): how to publish an asset, set who gets it, and take it back; and the two addresses a car asks.
- It is a part of the [ground station](https://github.com/perotheia/ground-station) and is installed with it: that
  repository's `docs/INSTALL-FLEET-HOST.md`, section "The depot".

| | |
|---|---|
| `gs_depot/` | the service `gs-depot`, the car's door. It only reads: `who.py` which car asks, `store.py` the station's store and its signed links, `app.py` the two addresses, `form.py` the form of an asset |
| `tools/asset.py` | the command for publishing: has a file signed, stores it, sets its state; for a person or a build tool |
| `Dockerfile` | the service's image: a user of its own, no access log |
| `tests/` | alone: stand-ins for the store, the update server and the signer; `test_station.py`: with the ground station's own programs |

**One form, two programs.** The ground station's `gs-api` writes the assets (`/api/assets`), `gs-depot` reads them.
`gs_depot/form.py` is the one definition of `asset.json`, of the kinds and of what may be a name, a version or a machine.
`gs-api` has the same file as `api/gs_api/assetform.py`, byte for byte, because its image is built without this repository;
the tests of both repositories compare the two. Change it here and copy it there.

## Tests

```sh
pip install fastapi uvicorn botocore pytest httpx
python -m pytest                                            # alone
GROUND_STATION_DIR=<a checkout of the ground station> python -m pytest      # and together with it
```
Together they need what the ground station's own tests need (its `api` package, `openssl`, `ssh-keygen`; the update tool is
fetched from its pinned image). What cannot run says NOT RUN and why.

## Release

A tag `vX.Y.Z` on main: the workflow runs the tests, looks into the image (`tools/image-contents.py`), publishes it as
`ghcr.io/perotheia/gs-depot:X.Y.Z` with GitHub's attestation, and makes a GitHub Release whose `image.txt` has its digest.
The ground station takes that line into its `docker-compose.images.yml`. A private repository is refused: GitHub attests
nothing for one, and a station could not check the image.

License: Apache-2.0.
