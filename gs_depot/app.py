"""The depot's door for cars, behind the gateway: what this car is offered, and a link to load it (docs/depot.md).

    GET /depot/v1/catalog?kind=KIND
    GET /depot/v1/file/KIND/NAME/VERSION/MACHINE/FILE
    GET /depot/healthz

It only reads. What is offered to whom is the word of the fleet's operators (the ground station's gs-api, /api/assets);
whose a thing is, the car checks itself, by the signature on it. NOTHING written here joins a unit with an asset: loads
are counted for each asset, and the counts are logged once an hour, not at the load, whose time would tell as much.
"""
from __future__ import annotations

import contextlib
import logging
import threading
from collections import Counter

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .form import Wrong, for_a_car, named, offered, place, to_be_removed
from .store import Store
from .who import Car, Refused, the_car

log = logging.getLogger("uvicorn.error")
NOT_OFFERED = "this car is not offered such an asset"       # the same words whether it is there or not
SAY_EVERY_S = 3600

loads: Counter = Counter()
_lock = threading.Lock()


def say_the_counts() -> None:
    with _lock:
        now, _ = dict(loads), loads.clear()
    for asset, n in sorted(now.items()):
        log.info("links given since the last count: %s %d", asset, n)


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI):
    app.state.store = Store()
    over = threading.Event()

    def count() -> None:
        while not over.wait(SAY_EVERY_S):
            say_the_counts()
    threading.Thread(target=count, daemon=True, name="counts").start()
    yield
    over.set()
    say_the_counts()


app = FastAPI(title="gs-depot", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)


@app.exception_handler(Refused)
async def _refused(_request: Request, e: Refused) -> JSONResponse:
    return JSONResponse(status_code=e.status, content={"detail": e.reason}, headers={"Cache-Control": "no-store"})


def car(authorization: str = Header(default="")) -> Car:
    return the_car(authorization)


@app.get("/depot/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/depot/v1/catalog")
def catalog(request: Request, kind: str = Query(pattern=r"^[a-z]{1,32}$"), who: Car = Depends(car)) -> JSONResponse:
    rows = [for_a_car(a) for a in request.app.state.store.assets(who.fleet, kind)
            if offered(a, who.unit) or to_be_removed(a)]
    return JSONResponse({"schema": 1, "kind": kind, "assets": rows}, headers={"Cache-Control": "no-store"})


@app.get("/depot/v1/file/{kind}/{name}/{version}/{machine}/{file}")
def file(request: Request, kind: str, name: str, version: str, machine: str, file: str, who: Car = Depends(car)) -> RedirectResponse:
    try:
        named(kind, name, version, machine)         # what cannot be a name is never asked of the store
        asset = request.app.state.store.asset(who.fleet, kind, name, version, machine)
    except Wrong:
        asset = None
    if asset is None or not offered(asset, who.unit) or file not in [p["file"] for p in (asset["signed"], asset.get("blob")) if p]:
        raise Refused(404, NOT_OFFERED)
    with _lock:
        loads[f"{who.fleet}/{place(asset)}/{file}"] += 1
    return RedirectResponse(request.app.state.store.link(asset, file), status_code=302, headers={"Cache-Control": "no-store"})
