"""The footer must be on every page, including the two that do not extend base.html.

login.html and error_db.html are standalone documents - they have to render before the
layout (or the database) can be relied on - so a footer added only to the layout would
silently miss them.
"""

from __future__ import annotations

import pytest

from app.config import reload_config

FOOTER = "© 2026 Daniel Kivi. Built with Claude Code"


@pytest.mark.parametrize("path", ["/", "/uus", "/k/1", "/logi", "/pakett", "/seaded"])
def test_footer_on_every_layout_page(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert FOOTER in response.text


def test_footer_on_the_login_page(engine, monkeypatch):
    from fastapi.testclient import TestClient

    from tests.conftest import build_app

    monkeypatch.setenv("APP_PASSWORD", "saladus")
    monkeypatch.setenv("SECRET_KEY", "stable-test-key")
    reload_config()

    with TestClient(build_app()) as client:
        assert FOOTER in client.get("/login").text


def test_footer_on_the_database_error_page():
    """Rendered directly: this page exists for the case where nothing else works."""
    from app.web import templates

    html = templates.get_template("error_db.html").render(
        request=None, detail="OperationalError", mock_mode=False, login_required=False
    )
    assert FOOTER in html


def test_footer_survives_an_htmx_partial_without_being_duplicated(client):
    """Partials are swapped into a page that already has a footer, so they must not
    carry one of their own."""
    client.post("/k/1/konverteeri")
    page = client.get("/k/1")
    assert page.text.count(FOOTER) == 1
