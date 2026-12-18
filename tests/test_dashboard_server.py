"""Dashboard concurrency and socket timeout safeguards."""

import socket

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from threading import Event, Thread
from urllib.request import urlopen

import pytest

from scripts.dashboard_server import DashboardServer


class ExampleHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        payload = b"dashboard available"

        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class ObservedServer(DashboardServer):

    def __init__(self, *args, **kwargs):
        self.accepted = Event()
        self.finished = Event()

        super().__init__(*args, **kwargs)

    def get_request(self):
        result = super().get_request()

        self.accepted.set()

        return result

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)

        finally:
            self.finished.set()


@contextmanager
def running_server(**kwargs):
    with ObservedServer(
        ("127.0.0.1", 0),
        ExampleHandler,
        **kwargs,
    ) as server:

        thread = Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )

        thread.start()

        try:
            yield server

        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_idle_client_does_not_block_requests():
    with running_server(
        max_workers=2,
        request_timeout=5,
    ) as server:

        with socket.create_connection(
            server.server_address,
            timeout=2,
        ):
            assert server.accepted.wait(2)

            port = server.server_address[1]

            with urlopen(
                f"http://127.0.0.1:{port}/",
                timeout=2,
            ) as response:

                assert response.status == 200
                assert response.read() == b"dashboard available"


def test_idle_client_times_out_and_releases_worker():
    with running_server(
        max_workers=1,
        request_timeout=0.2,
    ) as server:

        with socket.create_connection(
            server.server_address,
            timeout=2,
        ) as client:

            assert server.accepted.wait(2)
            assert client.recv(1) == b""

        assert server.finished.wait(2)

        port = server.server_address[1]

        with urlopen(
            f"http://127.0.0.1:{port}/",
            timeout=2,
        ) as response:

            assert response.status == 200


def test_worker_limit_rejects_excess_connection():
    with running_server(
        max_workers=1,
        request_timeout=5,
    ) as server:

        with socket.create_connection(
            server.server_address,
            timeout=2,
        ):
            assert server.accepted.wait(2)

            with socket.create_connection(
                server.server_address,
                timeout=2,
            ) as excess:

                try:
                    assert excess.recv(1) == b""

                except ConnectionResetError:
                    pass


@pytest.mark.parametrize("limit", [0, -1, True])
def test_invalid_worker_limit(limit):
    with pytest.raises(ValueError):
        DashboardServer(
            ("127.0.0.1", 0),
            ExampleHandler,
            max_workers=limit,
        )
