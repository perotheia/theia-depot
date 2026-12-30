"""The depot's bucket in the station's store, read only: what each fleet has, and a link to load one file.

A link is the store's own signed one (S3 presign): it names one file, holds ten minutes, takes ranges, and the store
checks it by itself, so no byte of a map goes through this program. It is signed for the station's public name, from
the configuration: the Host line of a request is the caller's word.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import quote, urlencode

from botocore.auth import S3SigV4Auth, S3SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from .form import place
from .who import Refused

logging.getLogger("botocore").setLevel(logging.WARNING)     # below that it writes every link that it signs, whatever our own level is
LINK_S = 600
KEPT = 256
DOWN = "the station's store does not answer"


class Store:
    def __init__(self, env=os.environ):
        self.endpoint = env.get("S3_ENDPOINT", "http://gs-s3:9000").rstrip("/")
        self.bucket = env.get("S3_DEPOT_BUCKET", "theia-depot")
        self.public = env.get("GS_DEPOT_PUBLIC", "").rstrip("/")
        self._key = Credentials(env.get("S3_ACCESS_KEY", ""), env.get("S3_SECRET_KEY", ""))
        if not self._key.access_key or not self._key.secret_key:
            raise RuntimeError("S3_DEPOT_ACCESS_KEY and S3_DEPOT_SECRET_KEY are not set in .env: gs-depot has a key of its own to the store "
                               "(the ground station's docs/INSTALL-FLEET-HOST.md, \"The depot\")")
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?", self.public):
            raise RuntimeError("GS_DEPOT_PUBLIC is the gateway's address as the cars have it, https://<name>")
        self._had: dict[str, tuple[str, dict]] = {}     # key -> the store's own tag of these bytes, and what they say
        self._lock = threading.Lock()

    def _get(self, key: str = "", query: dict | None = None) -> bytes | None:
        url = f"{self.endpoint}/{self.bucket}" + (f"/{quote(key)}" if key else "") + (f"?{urlencode(query, quote_via=quote)}" if query else "")
        asked = AWSRequest("GET", url)
        S3SigV4Auth(self._key, "s3", "us-east-1").add_auth(asked)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=dict(asked.headers)), timeout=10) as r:  # noqa: S310
                return r.read()
        except urllib.error.HTTPError as e:
            with e:
                if e.code == 404 and key:
                    return None
            raise Refused(503, DOWN) from None
        except OSError:
            raise Refused(503, DOWN) from None

    def asset(self, fleet: str, kind: str, name: str, version: str, machine: str) -> dict | None:
        body = self._get("/".join((fleet, kind, name, version, machine, "asset.json")))
        return _parsed(body) if body is not None else None

    def assets(self, fleet: str, kind: str) -> list[dict]:
        """Every asset of the kind that this fleet has, whatever its state. One is read again only when the store lists
        other bytes for it, so a state that was set counts from the next request on."""
        out, more = [], {}
        while True:
            try:
                page = ET.fromstring(self._get(query={"list-type": "2", "prefix": f"{fleet}/{kind}/", **more}))
            except ET.ParseError:
                raise Refused(503, DOWN) from None
            for row in page.iterfind("{*}Contents"):
                key, tag = row.findtext("{*}Key", ""), row.findtext("{*}ETag", "")
                if not key.endswith("/asset.json"):
                    continue
                had = self._had.get(key)
                if not had or had[0] != tag or not tag:
                    body = self._get(key)
                    if body is None:                        # deleted since the list was made
                        continue
                    had = (tag, _parsed(body))
                    with self._lock:
                        if len(self._had) >= KEPT:
                            self._had.clear()
                        self._had[key] = had
                out.append(had[1])
            after = page.findtext("{*}NextContinuationToken", "")
            if page.findtext("{*}IsTruncated", "") != "true" or not after:
                return out
            more = {"continuation-token": after}

    def link(self, asset: dict, file: str) -> str:
        key = f"{asset['fleet']}/{place(asset)}/{file}"
        asked = AWSRequest("GET", f"{self.public}/{self.bucket}/{quote(key)}")
        S3SigV4QueryAuth(self._key, "s3", "us-east-1", expires=LINK_S).add_auth(asked)
        return asked.url


def _parsed(body: bytes) -> dict:
    try:
        return json.loads(body)
    except ValueError:
        raise Refused(503, "the station's store has an asset that cannot be read") from None
