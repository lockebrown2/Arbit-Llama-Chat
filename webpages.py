"""The chat page, sent compressed, and not sent again while the browser's copy is current.

They are served with Cache-Control: no-cache, so browsers ask each time: the ETag turns that into an empty 304. Only
for whole files. Streams (chat answers, agent events) are never compressed, since that would hold them back."""
import gzip
import hashlib
from pathlib import Path

from fastapi import Request, Response

_cache: dict = {}  # (path, head) -> (mtime, size, body, gzipped, etag)


def _load(path: Path, head: str = "") -> tuple:
    st = path.stat()
    got = _cache.get((str(path), head))
    if not got or got[:2] != (st.st_mtime_ns, st.st_size):
        body = path.read_bytes().replace(b"</head>", head.encode() + b"</head>", 1) if head else path.read_bytes()
        got = (st.st_mtime_ns, st.st_size, body, gzip.compress(body, 9, mtime=0), hashlib.sha256(body).hexdigest()[:20])
        _cache[(str(path), head)] = got
    return got


def _takes_gzip(header: str) -> bool:
    for part in header.lower().split(","):
        name, _, q = part.partition(";")
        if name.strip() in ("gzip", "*"):
            try:
                return float(q.split("=", 1)[1]) > 0 if "=" in q else True
            except ValueError:
                return False
    return False


def page(request: Request, path: Path, media_type: str = "text/html", head: str = "") -> Response:
    """head: markup added at the end of the page's <head>."""
    _, _, body, zipped, tag = _load(Path(path), head)
    gz = _takes_gzip(request.headers.get("accept-encoding", ""))
    etag = f'"{tag}{"-gz" if gz else ""}"'
    headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
    seen = [x.strip().removeprefix("W/") for x in request.headers.get("if-none-match", "").split(",")]
    if etag in seen or "*" in seen:
        return Response(status_code=304, headers=headers)
    if gz:
        headers["Content-Encoding"] = "gzip"
    return Response(zipped if gz else body, media_type=media_type, headers=headers)
