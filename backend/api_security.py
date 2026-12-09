"""Same-origin guard for mutating API routes."""
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

_DEV_ORIGINS = {"localhost:5173", "localhost:5174"}


def require_same_origin(request: Request) -> None:
    """Reject cross-origin browser mutations (use as a route dependency).

    Origin present: its netloc must equal the Host header or be a Vite dev origin.
    Origin absent: allowed unless the browser says ``Sec-Fetch-Site: cross-site``.
    """
    origin = request.headers.get("origin")
    if origin is not None:
        netloc = urlsplit(origin).netloc.lower()
        host = (request.headers.get("host") or "").lower()
        if netloc and (netloc == host or netloc in _DEV_ORIGINS):
            return
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")
