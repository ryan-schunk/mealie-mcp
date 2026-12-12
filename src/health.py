"""
Health check for the Mealie MCP server.

GET /health (HTTP transport only) answers 200 only when the server can
actually do its job: Mealie is reachable and accepts the configured API token.
Otherwise it answers 503 and names the failed check. The body never contains
the token, the Mealie URL or user details.

Checks (each with a short timeout, results cached for HEALTH_CACHE_SECONDS):
  config  MEALIE_URL and MEALIE_API_TOKEN are set
  mealie  GET /api/app/about answers 200 (Mealie is up)
  auth    GET /api/users/self with the token answers 200 (token is valid)

`python -m src.health` (or `python src/health.py`) is the Docker HEALTHCHECK
entry point: with MCP_TRANSPORT=http it probes the running server's /health on
127.0.0.1:MCP_PORT; with stdio there is no HTTP server, so it runs the same
checks in-process. Exit 0 = healthy, 1 = unhealthy.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from typing import Any, Dict, Optional, Tuple

import httpx

DEFAULT_TIMEOUT = 4.0
DEFAULT_CACHE_SECONDS = 15.0

_cache: Dict[str, Any] = {"at": 0.0, "result": None}
_lock: Optional[asyncio.Lock] = None


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _describe_status(code: int) -> str:
    if code in (401, 403):
        return f"token rejected (HTTP {code})"
    return f"HTTP {code}"


async def check_mealie(
    base_url: Optional[str],
    token: Optional[str],
    timeout: float = DEFAULT_TIMEOUT,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Tuple[bool, Dict[str, str]]:
    """Run the health checks. Returns (healthy, {check: "ok" | reason})."""
    checks: Dict[str, str] = {}
    if not base_url or not token:
        missing = [n for n, v in (("MEALIE_URL", base_url), ("MEALIE_API_TOKEN", token)) if not v]
        checks["config"] = "missing " + ", ".join(missing)
        return False, checks
    checks["config"] = "ok"

    base = base_url.rstrip("/")
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=True, transport=transport
    ) as client:
        try:
            r = await client.get(f"{base}/api/app/about")
            checks["mealie"] = "ok" if r.status_code == 200 else _describe_status(r.status_code)
        except httpx.TimeoutException:
            checks["mealie"] = "timeout"
        except httpx.HTTPError as e:
            checks["mealie"] = f"unreachable ({type(e).__name__})"

        if checks["mealie"] != "ok":
            checks["auth"] = "skipped"
            return False, checks

        try:
            r = await client.get(
                f"{base}/api/users/self",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
            checks["auth"] = "ok" if r.status_code == 200 else _describe_status(r.status_code)
        except httpx.TimeoutException:
            checks["auth"] = "timeout"
        except httpx.HTTPError as e:
            checks["auth"] = f"unreachable ({type(e).__name__})"

    return all(v == "ok" for v in checks.values()), checks


async def health_status(now: Optional[float] = None) -> Tuple[int, Dict[str, Any]]:
    """Cached health result as (http_status, body)."""
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    ttl = _float_env("HEALTH_CACHE_SECONDS", DEFAULT_CACHE_SECONDS)
    async with _lock:
        now = time.monotonic() if now is None else now
        if _cache["result"] is None or now - _cache["at"] >= ttl:
            ok, checks = await check_mealie(
                os.environ.get("MEALIE_URL"),
                os.environ.get("MEALIE_API_TOKEN"),
                timeout=_float_env("HEALTH_TIMEOUT_SECONDS", DEFAULT_TIMEOUT),
            )
            _cache["result"] = (ok, checks)
            _cache["at"] = now
        ok, checks = _cache["result"]
    body = {"status": "ok" if ok else "fail", "checks": checks}
    return (200 if ok else 503), body


def reset_cache() -> None:
    _cache["at"] = 0.0
    _cache["result"] = None


def register(mcp) -> None:
    """Add GET /health to a FastMCP server (served by the HTTP transport)."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:  # noqa: ARG001
        code, body = await health_status()
        return JSONResponse(body, status_code=code, headers={"Cache-Control": "no-store"})


def main() -> int:
    """Docker HEALTHCHECK entry point."""
    if os.environ.get("MCP_TRANSPORT", "stdio") == "stdio":
        ok, checks = asyncio.run(
            check_mealie(os.environ.get("MEALIE_URL"), os.environ.get("MEALIE_API_TOKEN"))
        )
        print({"status": "ok" if ok else "fail", "checks": checks})
        return 0 if ok else 1

    port = os.environ.get("MCP_PORT", "8932")
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=8.0)
    except httpx.HTTPError as e:
        print(f"health endpoint unreachable: {type(e).__name__}")
        return 1
    print(r.text)
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
