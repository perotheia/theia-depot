"""Which car asks. Nothing in the request says it but the car's own token of the update server.

    the token   -> Mender's deviceauth checks it (the internal address that the gateway's own check uses)
    its subject -> Mender's id of the device; deviceauth's list says under which identity that device was accepted
    the identity-> the unit's name in the signer's register: its fleet, and whether it is active

All three are asked at every request and nothing is kept, so a revoked unit is out at its next one. Whoever of them does
not answer, or answers something else than it should: 503, and nobody is served (closed when in doubt). The two internal
addresses of deviceauth ask for no token of ours; they are closed to the outside by the gateway, which routes neither.
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from typing import NamedTuple
from urllib.parse import quote

TOKEN = re.compile(r"Bearer ([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")
MAX_TOKEN = 8192
MAX_ANSWER = 16 << 20


class Refused(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


class Car(NamedTuple):
    unit: str
    fleet: str


def _http(url: str, headers: dict | None = None) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5) as r:  # noqa: S310
            return r.status, r.read(MAX_ANSWER)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, b""


transport = _http       # the tests put the signer's own application and a stand-in for deviceauth here


def _ask(who: str, url: str, headers: dict | None = None) -> tuple[int, bytes]:
    try:
        return transport(url, headers)
    except OSError:
        raise Refused(503, f"{who} does not answer") from None


def _read(who: str, status: int, body: bytes):
    if status != 200:
        raise Refused(503, f"{who} does not answer as it should")
    try:
        return json.loads(body)
    except ValueError:
        raise Refused(503, f"{who} does not answer as it should") from None


def device_of(authorization: str) -> str:
    """Mender's id of the device whose token this is."""
    m = TOKEN.fullmatch(authorization) if len(authorization) <= MAX_TOKEN else None
    if not m:
        raise Refused(401, "a car asks with its own token of the update server")
    url = os.environ.get("DEVICEAUTH_URL", "http://deviceauth:8080").rstrip("/")
    status, _ = _ask("the update server", url + "/api/internal/v1/devauth/tokens/verify", {"Authorization": authorization})
    if status in (401, 403):            # not its token, one of a device that is no longer accepted; 403: it has run out
        raise Refused(401, "the update server does not take this token (any more)")
    if status != 200:
        raise Refused(503, "the update server does not answer as it should")
    part = m[1].split(".")[1]           # only now, when deviceauth has checked its signature
    try:
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        device = claims["sub"] if claims.get("mender.device") is True else ""
    except (ValueError, KeyError, AttributeError):
        device = ""
    if not isinstance(device, str) or not re.fullmatch(r"[0-9A-Za-z-]{1,64}", device):
        raise Refused(401, "this is no device's token")
    return device


def unit_of(device: str) -> str:
    """The identity under which the update server accepted this device: the unit's name in the register."""
    url = os.environ.get("DEVICEAUTH_URL", "http://deviceauth:8080").rstrip("/")
    # The open source server has no tenants: their part of the address is empty.
    rows = _read("the update server", *_ask("the update server", f"{url}/api/internal/v1/devauth/tenants//devices?id={quote(device)}"))
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise Refused(503, "the update server does not answer as it should")
    mine = [r for r in rows if r.get("id") == device]
    if len(mine) != 1 or mine[0].get("status") != "accepted":
        raise Refused(401, "the update server does not know this device (any more)")
    unit = (mine[0].get("identity_data") or {}).get("device_id")
    return unit if isinstance(unit, str) else ""


def the_car(authorization: str) -> Car:
    unit = unit_of(device_of(authorization))
    url = os.environ.get("GS_VAULT_URL", "http://gs-vault:8080").rstrip("/")
    register = _read("the signer (gs-vault)", *_ask("the signer (gs-vault)", url + "/v1/units"))
    if not isinstance(register, dict) or not isinstance(register.get("units"), list):
        raise Refused(503, "the signer (gs-vault) does not answer as it should")
    entry = [u for u in register["units"] if unit and isinstance(u, dict) and u.get("unit") == unit]
    if len(entry) != 1 or entry[0].get("state") != "active" or not entry[0].get("fleet"):
        raise Refused(403, "this car is no active unit of a fleet: the depot serves it nothing")
    return Car(unit, entry[0]["fleet"])
