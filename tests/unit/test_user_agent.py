"""The user agent must track the real browser version (H-E-B blocks stale ones)."""

from types import SimpleNamespace

from texas_grocery_mcp.auth import user_agent
from texas_grocery_mcp.auth.user_agent import (
    FALLBACK_USER_AGENT,
    matching_user_agent,
    saved_user_agent,
    user_agent_for_version,
)


def test_user_agent_uses_major_version():
    ua = user_agent_for_version("161.0.8219.4")
    assert "Chrome/161.0.0.0" in ua
    assert "Headless" not in ua


def test_bad_version_falls_back():
    assert user_agent_for_version("") == FALLBACK_USER_AGENT
    assert user_agent_for_version("abc") == FALLBACK_USER_AGENT


def test_matching_user_agent_is_saved_for_api_client(tmp_path, monkeypatch):
    monkeypatch.setattr(user_agent, "_path", lambda: tmp_path / "user_agent.txt")
    assert saved_user_agent() == FALLBACK_USER_AGENT
    ua = matching_user_agent(SimpleNamespace(version="163.0.1.2"))
    assert "Chrome/163.0.0.0" in ua
    assert saved_user_agent() == ua
