"""Browser requests from other origins must not change data."""
import pytest
from fastapi.testclient import TestClient

import main
from tests.test_main import client, test_db, upload_dir  # noqa: F401  (fixtures)

HOST = "192.168.1.100:8000"
OWN = f"http://{HOST}"
FRONTEND = "http://192.168.1.100:5173"
ALLOWED = "https://stuf.example"
FOREIGN = "http://other.example"

ITEM = {"name": "Item", "category": "Test Category", "quantity": 1}

# Every route that can change data, with a request that succeeds.
WRITING_ROUTES = {
    ("POST", "/upload/"): {"files": {"file": ("photo.png", b"data", "image/png")}},
    ("POST", "/items/"): {"json": ITEM},
    ("PUT", "/items/{item_id}"): {"json": {**ITEM, "name": "Changed"}},
    ("DELETE", "/items/{item_id}"): {},
    ("POST", "/items/{item_id}/increment"): {},
    ("POST", "/generate-all-qr-codes/"): {},
    ("POST", "/smart-add/"): {"json": {"photos": []}},
    ("POST", "/enhanced-smart-add/"): {"json": {"photos": []}},
}


def app_writing_routes():
    return {
        (method, route.path)
        for route in main.app.routes
        for method in getattr(route, "methods", None) or ()
        if method not in ("GET", "HEAD", "OPTIONS")
    }


@pytest.fixture
def api(client, upload_dir, monkeypatch):  # noqa: F811
    """A client for the API at a network address, without provider keys"""
    monkeypatch.setattr(main, "ALLOWED_ORIGINS", set())
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client.base_url = OWN
    return client


def test_every_writing_route_is_in_the_table():
    """A new writing route must be added to WRITING_ROUTES"""
    assert app_writing_routes() == set(WRITING_ROUTES)


@pytest.mark.parametrize("route", WRITING_ROUTES, ids=" ".join)
@pytest.mark.parametrize(
    "headers, accepted",
    [
        pytest.param({}, True, id="no-header"),
        pytest.param({"Origin": OWN}, True, id="own"),
        pytest.param({"Origin": FRONTEND}, False, id="frontend-not-listed"),
        pytest.param({"Origin": ALLOWED}, True, id="allowed"),
        pytest.param({"Origin": ALLOWED, "Sec-Fetch-Site": "cross-site"}, True, id="allowed-cross-site"),
        pytest.param({"Origin": FOREIGN}, False, id="foreign"),
        pytest.param({"Origin": "null"}, False, id="null"),
    ],
)
def test_writing_routes_by_origin(api, upload_dir, monkeypatch, route, headers, accepted):  # noqa: F811
    monkeypatch.setattr(main, "ALLOWED_ORIGINS", {ALLOWED})
    item_id = api.post("/items/", json=ITEM).json()["id"]
    before = api.get("/items/").json()
    method, path = route

    response = api.request(method, path.format(item_id=item_id), headers=headers, **WRITING_ROUTES[route])

    if accepted:
        assert response.status_code == 200
    else:
        assert response.status_code == 403
        assert "access-control-allow-origin" not in response.headers
        assert api.get("/items/").json() == before
        assert list(upload_dir.iterdir()) == []


@pytest.mark.parametrize(
    "host, headers, accepted",
    [
        # The app on its documented port, on localhost and over the network
        (HOST, {"Origin": FRONTEND}, True),
        ("localhost:8000", {"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-site"}, True),
        ("[::1]:8000", {"Origin": "http://[::1]:5173"}, True),
        # Another host, port or scheme is another origin
        (HOST, {"Origin": "http://other.example:5173"}, False),
        (HOST, {"Origin": "http://other.example:8000"}, False),
        (HOST, {"Origin": "http://192.168.1.100:9000"}, False),
        (HOST, {"Origin": "http://192.168.1.100"}, False),
        (HOST, {"Origin": "https://192.168.1.100:8000"}, False),
        (HOST, {"Origin": "http://192.168.1.100:8000.other.example"}, False),
        (HOST, {"Origin": ""}, False),
        (HOST, {"Origin": "null", "Sec-Fetch-Site": "same-origin"}, False),
        # The browser says where a request comes from, even if a proxy changed Host or the scheme
        ("localhost:8000", {"Origin": "https://stuf.example", "Sec-Fetch-Site": "same-origin"}, True),
        ("localhost:8000", {"Origin": "http://localhost:8000", "Sec-Fetch-Site": "cross-site"}, False),
        (HOST, {"Sec-Fetch-Site": "cross-site"}, False),
        (HOST, {"Sec-Fetch-Site": "same-site"}, False),
        (HOST, {"Sec-Fetch-Site": "same-origin"}, True),
        # Forwarded headers from an unknown client are not trusted
        (HOST, {"Origin": FOREIGN, "X-Forwarded-Host": "other.example"}, False),
        (HOST, {"Origin": FOREIGN, "Forwarded": "host=other.example;proto=http"}, False),
    ],
)
def test_default_origins(api, host, headers, accepted):
    response = api.post("/items/", json=ITEM, headers={"Host": host, **headers})
    assert response.status_code == (200 if accepted else 403)
    assert len(api.get("/items/").json()) == int(accepted)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "CUSTOM"])
def test_check_runs_before_routing(api, method):
    """The check does not depend on a route, so new routes are covered by default"""
    headers = {"Origin": FOREIGN}
    assert api.request(method, "/no-such-route", headers=headers).status_code == 403
    assert api.request(method, "/no-such-route").status_code == 404


def test_cors_headers_only_for_allowed_origins(api):
    allowed = api.get("/items/", headers={"Origin": FRONTEND})
    assert allowed.headers["access-control-allow-origin"] == FRONTEND
    assert "Origin" in allowed.headers["vary"]
    assert "access-control-allow-origin" not in api.get("/items/", headers={"Origin": FOREIGN}).headers

    for origin, status in ((FRONTEND, 200), (FOREIGN, 400), ("null", 400)):
        headers = {"Origin": origin, "Access-Control-Request-Method": "DELETE"}
        preflight = api.options("/items/1", headers=headers)
        assert preflight.status_code == status
        assert ("access-control-allow-origin" in preflight.headers) == (status == 200)
