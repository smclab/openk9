import pytest
from fastapi.testclient import TestClient

from main import BaseRequest, app

client = TestClient(app)


def _field_names(form):
    return {field["name"] for field in form["fields"]}


def test_sitemap_form_returns_sitemap_fields():
    response = client.get("/sitemap/form")

    assert response.status_code == 200
    names = _field_names(response.json())
    assert "sitemapUrls" in names
    assert "startUrls" not in names


def test_urls_form_returns_url_fields():
    response = client.get("/urls/form")

    assert response.status_code == 200
    names = _field_names(response.json())
    assert "startUrls" in names
    assert "sitemapUrls" not in names


def test_sitemap_and_urls_forms_differ():
    sitemap_form = client.get("/sitemap/form").json()
    urls_form = client.get("/urls/form").json()

    assert sitemap_form != urls_form


def _field(form, name):
    return next(field for field in form["fields"] if field["name"] == name)


def _default(field):
    return next(v["value"] for v in field["values"] if v["isDefault"])


@pytest.mark.parametrize("path", ["/sitemap/form", "/urls/form"])
def test_cert_verification_default_matches_connector(path):
    field = _field(client.get(path).json(), "certVerification")

    assert _default(field) is BaseRequest.model_fields["certVerification"].default


@pytest.mark.parametrize("path", ["/sitemap/form", "/urls/form"])
def test_playwright_timeout_default_matches_connector_and_is_valid(path):
    field = _field(client.get(path).json(), "playwrightTimeout")

    default = _default(field)
    assert default == BaseRequest.model_fields["playwrightTimeout"].default
    assert field["validator"]["min"] <= default <= field["validator"]["max"]
