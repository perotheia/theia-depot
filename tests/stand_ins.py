"""As much of the station's store (S3) as gs-depot asks of it: one object, and the list of a prefix, in pages."""
from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit


class Store(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.objects: dict[str, bytes] = {}         # "<bucket>/<key>"
        self.asked: list[tuple[str, str]] = []
        self.away = False
        self.page = 1000
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def json(self, key: str) -> dict:
        return json.loads(self.objects[f"theia-depot/{key}"])


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        s: Store = self.server
        at = urlsplit(self.path)
        key, query = unquote(at.path).lstrip("/"), parse_qs(at.query)
        s.asked.append(("GET", key))
        if s.away:
            return self._say(503, b"")
        if "list-type" in query:
            return self._say(200, self._list(key.strip("/"), query))
        self._say(200, s.objects[key]) if key in s.objects else self._say(404, b"<Error><Code>NoSuchKey</Code></Error>")

    def _list(self, bucket: str, query: dict) -> bytes:
        s: Store = self.server
        prefix, after = query.get("prefix", [""])[0], query.get("continuation-token", [""])[0]
        keys = sorted(k[len(bucket) + 1:] for k in s.objects if k.startswith(f"{bucket}/{prefix}"))
        keys = [k for k in keys if k > after]
        rows = "".join(f"<Contents><Key>{quote(k)}</Key><ETag>&#34;{hashlib.md5(s.objects[f'{bucket}/{k}']).hexdigest()}&#34;</ETag></Contents>"
                       for k in keys[:s.page])
        more = len(keys) > s.page
        return ('<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<IsTruncated>{str(more).lower()}</IsTruncated>{rows}"
                + (f"<NextContinuationToken>{keys[s.page - 1]}</NextContinuationToken>" if more else "") + "</ListBucketResult>").encode()

    def _say(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
