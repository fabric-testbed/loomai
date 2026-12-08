"""The sign-in page renders for anonymous visitors and states what it must.

The page carries factual claims (storage persistence, what is recorded) that
were checked against the spawner and docs/LANGFUSE.md; these tests pin the
wording so an edit that changes a claim is a deliberate one.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.templates import templates


@pytest.fixture
def client():
    # No context manager: the lifespan talks to the proxy and Kubernetes.
    return TestClient(app)


def test_login_page_renders_without_a_session(client):
    resp = client.get("/hub/login", follow_redirects=False)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "Sign in" in resp.text


def test_cilogon_button_points_at_login_start(client):
    html = client.get("/hub/login").text
    assert 'href="/hub/login/start"' in html
    assert "Sign in with CILogon" in html


def test_you_need_section(client):
    html = client.get("/hub/login").text
    assert "You need" in html
    assert "A FABRIC account and membership in an active project." in html
    assert 'href="https://portal.fabric-testbed.net"' in html


def test_privacy_note(client):
    html = client.get("/hub/login").text
    assert "LoomAI records usage data" in html
    assert "assistant conversations is shared only if you turn that on" in html


def test_header_and_footer_links(client):
    html = client.get("/hub/login").text
    for url in (
        "https://learn.fabric-testbed.net",
        "https://github.com/fabric-testbed/loomai",
        "https://doi.org/10.1145/3785462.3815878",
        "https://learn.fabric-testbed.net/forums/",
    ):
        assert f'href="{url}"' in html
    assert "/hub/static/img/fabric-logo-light.png" in html


def test_login_page_loads_no_external_scripts_or_fonts(client):
    html = client.get("/hub/login").text
    assert "<script" not in html
    assert "fonts.googleapis.com" not in html


@pytest.mark.parametrize(
    "name, ctx",
    [
        ("error.html", {"heading": "Oops", "message": "msg", "show_portal_help": False}),
        ("spawn.html", {}),
        ("admin.html", {"users": [], "servers": []}),
    ],
)
def test_other_pages_keep_the_hub_header(name, ctx):
    # base.html gained a {% block page %} wrapper for the sign-in page; pages
    # that do not override it must still get the standard header.
    html = templates.get_template(name).render(hub_prefix="/hub", **ctx)
    assert 'class="hub-header"' in html
    assert 'class="hub-content"' in html
