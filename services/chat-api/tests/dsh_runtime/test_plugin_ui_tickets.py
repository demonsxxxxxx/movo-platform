import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.endpoints import dsh_plugin_ui
from app.dsh_runtime.plugin_ui.tickets import PluginUiTickets


def test_plugin_ui_ticket_is_scoped_signed_and_expires(monkeypatch):
    clock = 1000
    monkeypatch.setattr(time, "time", lambda: clock)
    tickets = PluginUiTickets("s" * 48, lifetime_seconds=60)
    token = tickets.issue(tenant_id="tenant", user_id="user", plugin_id="plugin",
                          plugin_version="1.0.0", profile_version="profile")
    claim = tickets.verify(token)
    assert (claim.tenant_id, claim.user_id, claim.plugin_id) == ("tenant", "user", "plugin")
    with pytest.raises(ValueError):
        tickets.verify(token[:-1] + ("x" if token[-1] != "x" else "y"))
    monkeypatch.setattr(time, "time", lambda: clock + 61)
    with pytest.raises(ValueError):
        tickets.verify(token)


@pytest.mark.parametrize("login_remaining,expected", [(None, 3600), (8 * 3600, 7200), (80, 80)])
def test_launch_cookie_cannot_extend_the_signed_ticket(monkeypatch, login_remaining, expected):
    now = 1_800_000_000
    monkeypatch.setattr(time, "time", lambda: now)
    tickets = PluginUiTickets("s" * 48)
    scope = {} if login_remaining is None else {
        "mcp_isolation": "mcp-login:" + "a" * 64, "login_expires_at": now + login_remaining,
    }
    token = tickets.issue(tenant_id="tenant", user_id="user", plugin_id="plugin",
                          plugin_version="1.0.0", profile_version="profile", **scope)
    assert tickets.verify(token).expires_at == now + expected
    monkeypatch.setattr(dsh_plugin_ui, "_service", lambda: SimpleNamespace(tickets=tickets))
    api = FastAPI()
    api.include_router(dsh_plugin_ui.router)
    client = TestClient(api, follow_redirects=False)
    now += 30
    response = client.get("/plugin-ui/launch", params={"ticket": token})
    assert response.status_code == 303
    assert f"Max-Age={expected - 30};" in response.headers["set-cookie"]
    now += expected - 30
    assert client.get("/plugin-ui/launch", params={"ticket": token}).status_code == 403
    if scope:
        with pytest.raises(ValueError, match="expired plugin login"):
            tickets.issue(tenant_id="tenant", user_id="user", plugin_id="plugin", plugin_version="1.0.0",
                          profile_version="profile", mcp_isolation=scope["mcp_isolation"], login_expires_at=now)
