"""HTTP and rendering safeguards for the read-only dashboard."""

import json

from http.client import HTTPConnection
from http.server import HTTPServer
from threading import Thread

import pytest

from scripts import serve_dashboard as dashboard


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_dashboard",
        lambda: {"hostname": "test-host"},
    )

    monkeypatch.setattr(
        dashboard,
        "render_page",
        lambda data: "<html>Infrastructure Intelligence</html>",
    )

    with HTTPServer(
        ("127.0.0.1", 0),
        dashboard.DashboardHandler,
    ) as httpd:

        thread = Thread(
            target=httpd.serve_forever,
            daemon=True,
        )

        thread.start()

        try:
            yield httpd.server_address[1]
        finally:
            httpd.shutdown()
            thread.join(timeout=5)


def request(port, path="/", *, host=None, method="GET"):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)

    try:
        conn.request(
            method,
            path,
            headers={
                "Host": host or f"127.0.0.1:{dashboard.PORT}"
            },
        )

        response = conn.getresponse()

        return (
            response.status,
            dict(response.getheaders()),
            response.read().decode("utf-8"),
        )
    finally:
        conn.close()


def test_dashboard_home(server):
    status, headers, body = request(server)

    assert status == 200
    assert "Infrastructure Intelligence" in body
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_dashboard_query_parameter_routing(server):
    status, _, body = request(
        server,
        "/?utm_source=chatgpt.com",
    )

    assert status == 200
    assert "Infrastructure Intelligence" in body


def test_dashboard_json_api(server):
    status, headers, body = request(
        server,
        "/api/health?refresh=1",
    )

    assert status == 200
    assert "application/json" in headers["Content-Type"]
    assert json.loads(body)["hostname"] == "test-host"


def test_dashboard_unknown_route(server):
    status, _, _ = request(server, "/unknown")

    assert status == 404


def test_dashboard_invalid_host(server):
    status, _, _ = request(
        server,
        host="invalid.example",
    )

    assert status == 400


def test_dashboard_unavailable_data(server, monkeypatch):
    def fail():
        raise RuntimeError("private internal error")

    monkeypatch.setattr(
        dashboard,
        "collect_dashboard",
        fail,
    )

    status, _, body = request(server)

    assert status == 503
    assert "private internal error" not in body


def test_dashboard_rejects_post(server):
    status, _, _ = request(server, method="POST")

    assert status == 501


def test_dashboard_escapes_html():
    result = dashboard.metric_card(
        "<script>",
        "<unsafe>",
    )

    assert "<script>" not in result
    assert "&lt;script&gt;" in result
    assert "&lt;unsafe&gt;" in result


def test_dashboard_missing_metric():
    assert dashboard.display(None) == "Unavailable"
    assert dashboard.display(13.5, "%") == "13.50%"


def test_dashboard_history_route(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_history",
        lambda hours: {"hours": hours},
    )

    monkeypatch.setattr(
        dashboard,
        "render_history",
        lambda data: f'<html>{data["hours"]} hours</html>',
    )

    status, _, body = request(server, "/history?hours=6")

    assert status == 200
    assert "6 hours" in body


def test_dashboard_history_api(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_history",
        lambda hours: {"hours": hours},
    )

    status, headers, body = request(
        server,
        "/api/history?hours=24",
    )

    assert status == 200
    assert "application/json" in headers["Content-Type"]
    assert json.loads(body)["hours"] == 24


def test_dashboard_history_invalid_range(server):
    status, _, _ = request(
        server,
        "/history?hours=100000",
    )

    assert status == 400


def test_dashboard_history_ambiguous_range(server):
    status, _, _ = request(
        server,
        "/history?hours=1&hours=24",
    )

    assert status == 400


def test_dashboard_network_route(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_network",
        lambda hours: {"hours": hours},
    )

    monkeypatch.setattr(
        dashboard,
        "render_network",
        lambda data: f'<html>{data["hours"]} hours</html>',
    )

    status, _, body = request(server, "/network?hours=6")

    assert status == 200
    assert "6 hours" in body


def test_dashboard_network_api(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_network",
        lambda hours: {"hours": hours},
    )

    status, headers, body = request(
        server,
        "/api/network?hours=24",
    )

    assert status == 200
    assert "application/json" in headers["Content-Type"]
    assert json.loads(body)["hours"] == 24


def test_dashboard_network_invalid_range(server):
    status, _, _ = request(
        server,
        "/network?hours=1000",
    )

    assert status == 400


def test_dashboard_incident_route(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_incidents",
        lambda hours: {"hours": hours},
    )

    monkeypatch.setattr(
        dashboard,
        "render_incidents",
        lambda data: f'<html>{data["hours"]} hours</html>',
    )

    status, _, body = request(server, "/incidents")

    assert status == 200
    assert "24 hours" in body


def test_dashboard_incident_api(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_incidents",
        lambda hours: {"hours": hours},
    )

    status, headers, body = request(
        server,
        "/api/incidents?hours=6",
    )

    assert status == 200
    assert "application/json" in headers["Content-Type"]
    assert json.loads(body)["hours"] == 6


def test_dashboard_incident_invalid_range(server):
    status, _, _ = request(
        server,
        "/incidents?hours=999",
    )

    assert status == 400


def test_dashboard_adaptive_route(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_adaptive",
        lambda: {"mode": "shadow"},
    )

    monkeypatch.setattr(
        dashboard,
        "render_adaptive",
        lambda data: "<html>Adaptive anomaly detection</html>",
    )

    status, _, body = request(server, "/adaptive")

    assert status == 200
    assert "Adaptive anomaly detection" in body


def test_dashboard_adaptive_api(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_adaptive",
        lambda: {"mode": "shadow"},
    )

    status, headers, body = request(
        server,
        "/api/adaptive",
    )

    assert status == 200
    assert "application/json" in headers["Content-Type"]
    assert json.loads(body)["mode"] == "shadow"


def test_dashboard_adaptive_unavailable(server, monkeypatch):
    def fail():
        raise RuntimeError("Private adaptive error")

    monkeypatch.setattr(
        dashboard,
        "collect_adaptive",
        fail,
    )

    status, _, body = request(server, "/adaptive")

    assert status == 503
    assert "Private adaptive error" not in body


def test_dashboard_operations_route(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_operations",
        lambda: {"status": "available"},
    )

    monkeypatch.setattr(
        dashboard,
        "render_operations",
        lambda data: "<html>Infrastructure operations</html>",
    )

    status, _, body = request(server, "/operations")

    assert status == 200
    assert "Infrastructure operations" in body


def test_dashboard_operations_api(server, monkeypatch):
    monkeypatch.setattr(
        dashboard,
        "collect_operations",
        lambda: {"status": "available"},
    )

    status, headers, body = request(
        server,
        "/api/operations",
    )

    assert status == 200
    assert "application/json" in headers["Content-Type"]
    assert json.loads(body)["status"] == "available"
