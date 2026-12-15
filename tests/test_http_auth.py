"""Bearer-token check for the HTTP transports (MCP_AUTH_TOKEN)."""

from __future__ import annotations

import asyncio
import secrets
import warnings

import pytest
from starlette.testclient import TestClient

from ddb_explorer_mcp import server as srv

TOKEN = secrets.token_urlsafe(32)


async def _ok_app(scope, receive, send):
    """Inner ASGI app: answers 200 'ok' so a test can tell it was reached."""
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.fixture
def client():
    return TestClient(srv.BearerAuthMiddleware(_ok_app, TOKEN))


class TestBearerAuthMiddleware:
    def test_missing_header_is_401(self, client):
        r = client.post("/mcp")
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith("Bearer")
        assert r.json() == {"error": "unauthorized"}

    def test_get_without_header_is_401(self, client):
        r = client.get("/anything")
        assert r.status_code == 401

    def test_wrong_token_is_401(self, client):
        r = client.post("/mcp", headers={"Authorization": f"Bearer {secrets.token_urlsafe(32)}"})
        assert r.status_code == 401

    def test_token_prefix_is_401(self, client):
        r = client.post("/mcp", headers={"Authorization": f"Bearer {TOKEN[:-1]}"})
        assert r.status_code == 401

    def test_token_with_suffix_is_401(self, client):
        r = client.post("/mcp", headers={"Authorization": f"Bearer {TOKEN}x"})
        assert r.status_code == 401

    def test_wrong_scheme_is_401(self, client):
        r = client.post("/mcp", headers={"Authorization": f"Basic {TOKEN}"})
        assert r.status_code == 401

    def test_bare_token_without_scheme_is_401(self, client):
        r = client.post("/mcp", headers={"Authorization": TOKEN})
        assert r.status_code == 401

    def test_empty_bearer_is_401(self, client):
        r = client.post("/mcp", headers={"Authorization": "Bearer "})
        assert r.status_code == 401

    def test_correct_token_reaches_app(self, client):
        r = client.post("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200
        assert r.text == "ok"

    def test_scheme_is_case_insensitive(self, client):
        r = client.post("/mcp", headers={"Authorization": f"bearer {TOKEN}"})
        assert r.status_code == 200

    def test_401_does_not_echo_presented_token(self, client):
        guess = secrets.token_urlsafe(32)
        r = client.post("/mcp", headers={"Authorization": f"Bearer {guess}"})
        assert r.status_code == 401
        assert guess not in r.text
        assert all(guess not in v for v in r.headers.values())

    def test_uses_constant_time_compare(self, client, monkeypatch):
        calls = []
        real = srv.hmac.compare_digest

        def spy(a, b):
            calls.append((a, b))
            return real(a, b)

        monkeypatch.setattr(srv.hmac, "compare_digest", spy)
        client.post("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
        client.post("/mcp", headers={"Authorization": "Bearer short"})
        assert len(calls) == 2
        # Both sides are fixed-length digests, so the compare time does not
        # depend on the length of the presented token either.
        assert all(len(a) == len(b) for a, b in calls)

    def test_empty_token_is_refused(self):
        with pytest.raises(ValueError):
            srv.BearerAuthMiddleware(_ok_app, "")

    def test_lifespan_passes_through(self):
        seen = []

        async def inner(scope, receive, send):
            seen.append(scope["type"])

        mw = srv.BearerAuthMiddleware(inner, TOKEN)
        asyncio.run(mw({"type": "lifespan"}, None, None))
        assert seen == ["lifespan"]

    def test_websocket_without_token_is_closed(self):
        reached = []
        sent = []

        async def inner(scope, receive, send):
            reached.append(True)

        async def send(message):
            sent.append(message)

        mw = srv.BearerAuthMiddleware(inner, TOKEN)
        asyncio.run(mw({"type": "websocket", "headers": []}, None, send))
        assert reached == []
        assert sent == [{"type": "websocket.close", "code": 1008}]


class TestLoadAuthToken:
    def test_unset_returns_none(self, monkeypatch):
        monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
        assert srv._load_auth_token() is None

    def test_blank_returns_none(self, monkeypatch):
        monkeypatch.setenv("MCP_AUTH_TOKEN", "   ")
        assert srv._load_auth_token() is None

    def test_short_token_stops_the_server(self, monkeypatch):
        monkeypatch.setenv("MCP_AUTH_TOKEN", "x" * (srv.MIN_AUTH_TOKEN_LENGTH - 1))
        with pytest.raises(SystemExit) as exc:
            srv._load_auth_token()
        # The message names the variable but never the value.
        assert "MCP_AUTH_TOKEN" in str(exc.value)
        assert "x" * (srv.MIN_AUTH_TOKEN_LENGTH - 1) not in str(exc.value)

    def test_valid_token_is_stripped(self, monkeypatch):
        monkeypatch.setenv("MCP_AUTH_TOKEN", f"  {TOKEN}\n")
        assert srv._load_auth_token() == TOKEN


class TestBuildHttpApp:
    def test_without_token_app_is_not_wrapped(self):
        app = srv._build_http_app("streamable-http", None)
        assert not isinstance(app, srv.BearerAuthMiddleware)

    def test_with_token_streamable_http_is_wrapped(self):
        app = srv._build_http_app("streamable-http", TOKEN)
        assert isinstance(app, srv.BearerAuthMiddleware)

    def test_with_token_sse_is_wrapped(self):
        app = srv._build_http_app("sse", TOKEN)
        assert isinstance(app, srv.BearerAuthMiddleware)


class TestMainDispatch:
    @pytest.mark.parametrize(
        ("transport", "expected"), [("http", "streamable-http"), ("sse", "sse")]
    )
    def test_http_transports_serve_with_token(self, monkeypatch, transport, expected):
        served = []
        monkeypatch.setattr(srv, "TRANSPORT", transport)
        monkeypatch.setenv("MCP_TRANSPORT", transport)
        monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
        monkeypatch.setattr(srv, "_serve_http", lambda t, tok: served.append((t, tok)))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            srv.main()
        assert served == [(expected, TOKEN)]

    def test_short_token_stops_before_serving(self, monkeypatch):
        served = []
        monkeypatch.setattr(srv, "TRANSPORT", "http")
        monkeypatch.setenv("MCP_TRANSPORT", "http")
        monkeypatch.setenv("MCP_AUTH_TOKEN", "too-short")
        monkeypatch.setattr(srv, "_serve_http", lambda t, tok: served.append((t, tok)))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with pytest.raises(SystemExit):
                srv.main()
        assert served == []

    def test_startup_line_does_not_print_token(self, monkeypatch, capsys):
        monkeypatch.setattr(srv, "TRANSPORT", "http")
        monkeypatch.setenv("MCP_TRANSPORT", "http")
        monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
        monkeypatch.setattr(srv, "_serve_http", lambda t, tok: None)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            srv.main()
        err = capsys.readouterr().err
        assert "auth=bearer" in err
        assert TOKEN not in err


class TestSecurityWarnings:
    def test_no_missing_auth_warning_when_token_set(self, monkeypatch):
        monkeypatch.setenv("MCP_TRANSPORT", "http")
        monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            srv._check_credential_security()
        assert not any("without built-in authentication" in str(x.message) for x in w)

    def test_missing_auth_warning_names_the_variable(self, monkeypatch):
        monkeypatch.setenv("MCP_TRANSPORT", "http")
        monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            srv._check_credential_security()
        msgs = [str(x.message) for x in w if "without built-in authentication" in str(x.message)]
        assert msgs
        assert "MCP_AUTH_TOKEN" in msgs[0]


class TestStreamableHttpEndToEnd:
    """The real MCP app behind the check: no token, no MCP session."""

    def test_initialize_needs_the_token(self):
        app = srv._build_http_app("streamable-http", TOKEN)
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        }
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        with TestClient(app, base_url="http://127.0.0.1:8765") as c:
            denied = c.post("/mcp", json=init, headers=headers)
            assert denied.status_code == 401

            allowed = c.post(
                "/mcp", json=init, headers={**headers, "Authorization": f"Bearer {TOKEN}"}
            )
            assert allowed.status_code == 200
            assert "mcp-session-id" in allowed.headers
