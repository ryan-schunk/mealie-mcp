"""Tests for the /health endpoint and the Docker HEALTHCHECK entry point."""

import asyncio
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import health  # noqa: E402

BASE = "http://mealie.test"
TOKEN = "secret-token-value"


def make_transport(about=200, users=200, raise_on=None, exc=httpx.ConnectError):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if raise_on and request.url.path == raise_on:
            raise exc("boom", request=request)
        if request.url.path == "/api/app/about":
            return httpx.Response(about, json={"version": "v2"})
        if request.url.path == "/api/users/self":
            if request.headers.get("Authorization") != f"Bearer {TOKEN}":
                return httpx.Response(401)
            return httpx.Response(users, json={"username": "someone", "email": "x@y"})
        return httpx.Response(404)

    t = httpx.MockTransport(handler)
    t.calls = calls
    return t


def run(coro):
    return asyncio.run(coro)


def test_healthy_when_mealie_up_and_token_valid():
    t = make_transport()
    ok, checks = run(health.check_mealie(BASE, TOKEN, transport=t))
    assert ok is True
    assert checks == {"config": "ok", "mealie": "ok", "auth": "ok"}
    assert [c.url.path for c in t.calls] == ["/api/app/about", "/api/users/self"]


def test_missing_config_fails_without_network():
    t = make_transport()
    ok, checks = run(health.check_mealie(None, "", transport=t))
    assert ok is False
    assert checks["config"] == "missing MEALIE_URL, MEALIE_API_TOKEN"
    assert t.calls == []


def test_rejected_token_fails_auth():
    ok, checks = run(health.check_mealie(BASE, "wrong", transport=make_transport()))
    assert ok is False
    assert checks["mealie"] == "ok"
    assert checks["auth"] == "token rejected (HTTP 401)"


def test_mealie_server_error_skips_auth():
    t = make_transport(about=502)
    ok, checks = run(health.check_mealie(BASE, TOKEN, transport=t))
    assert ok is False
    assert checks["mealie"] == "HTTP 502"
    assert checks["auth"] == "skipped"
    assert len(t.calls) == 1


def test_mealie_unreachable():
    t = make_transport(raise_on="/api/app/about")
    ok, checks = run(health.check_mealie(BASE, TOKEN, transport=t))
    assert ok is False
    assert checks["mealie"] == "unreachable (ConnectError)"


def test_mealie_timeout():
    t = make_transport(raise_on="/api/users/self", exc=httpx.ReadTimeout)
    ok, checks = run(health.check_mealie(BASE, TOKEN, transport=t))
    assert ok is False
    assert checks["auth"] == "timeout"


@pytest.fixture
def fake_check(monkeypatch):
    health.reset_cache()
    state = {"n": 0, "result": (True, {"config": "ok", "mealie": "ok", "auth": "ok"})}

    async def fake(base_url, token, timeout=health.DEFAULT_TIMEOUT, transport=None):
        state["n"] += 1
        return state["result"]

    monkeypatch.setattr(health, "check_mealie", fake)
    monkeypatch.setenv("HEALTH_CACHE_SECONDS", "15")
    yield state
    health.reset_cache()


def test_health_status_ok_and_cached(fake_check):
    code, body = run(health.health_status(now=1000.0))
    assert code == 200 and body["status"] == "ok"
    run(health.health_status(now=1010.0))
    assert fake_check["n"] == 1
    fake_check["result"] = (False, {"config": "ok", "mealie": "timeout", "auth": "skipped"})
    code, body = run(health.health_status(now=1016.0))
    assert fake_check["n"] == 2
    assert code == 503
    assert body == {"status": "fail", "checks": {"config": "ok", "mealie": "timeout", "auth": "skipped"}}


def test_health_route_via_starlette(fake_check, monkeypatch):
    from fastmcp import FastMCP
    from starlette.testclient import TestClient

    mcp = FastMCP("t")
    health.register(mcp)
    app = mcp.http_app()
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        health.reset_cache()
        fake_check["result"] = (False, {"config": "ok", "mealie": "ok", "auth": "token rejected (HTTP 401)"})
        r = client.get("/health")
        assert r.status_code == 503
        assert r.json()["checks"]["auth"] == "token rejected (HTTP 401)"
        assert TOKEN not in r.text


def test_server_registers_health_route():
    import server  # noqa: F401  (registration happens at import)

    paths = [getattr(r, "path", None) for r in server.mcp._additional_http_routes]
    assert "/health" in paths


def test_main_http_mode(monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "http")
    monkeypatch.setenv("MCP_PORT", "8932")
    seen = {}

    def fake_get(url, timeout):
        seen["url"] = url
        return httpx.Response(503, text='{"status":"fail"}')

    monkeypatch.setattr(health.httpx, "get", fake_get)
    assert health.main() == 1
    assert seen["url"] == "http://127.0.0.1:8932/health"

    monkeypatch.setattr(health.httpx, "get", lambda url, timeout: httpx.Response(200, text="{}"))
    assert health.main() == 0

    def refuse(url, timeout):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(health.httpx, "get", refuse)
    assert health.main() == 1


def test_main_stdio_mode_runs_checks_in_process(monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    monkeypatch.delenv("MEALIE_URL", raising=False)
    monkeypatch.delenv("MEALIE_API_TOKEN", raising=False)
    assert health.main() == 1
