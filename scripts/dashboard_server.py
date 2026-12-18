"""Bounded concurrent HTTP serving for the private dashboard."""

import sys

from http.server import ThreadingHTTPServer
from threading import BoundedSemaphore


class DashboardServer(ThreadingHTTPServer):
    """Limit concurrent clients and bound socket inactivity."""

    daemon_threads = True

    def __init__(
        self,
        address,
        handler,
        *,
        max_workers=4,
        request_timeout=5.0,
    ):
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("Invalid worker limit")

        if not 0 < request_timeout <= 60:
            raise ValueError("Invalid socket timeout")

        self.worker_slots = BoundedSemaphore(max_workers)
        self.request_timeout = request_timeout

        super().__init__(address, handler)

    def get_request(self):
        request, address = super().get_request()

        request.settimeout(self.request_timeout)

        return request, address

    def process_request(self, request, client_address):
        if not self.worker_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return

        try:
            super().process_request(request, client_address)

        except BaseException:
            self.worker_slots.release()
            raise

    def process_request_thread(
        self, request, client_address
    ):
        try:
            super().process_request_thread(
                request, client_address
            )

        finally:
            self.worker_slots.release()

    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]

        if isinstance(
            error,
            (
                BrokenPipeError,
                ConnectionResetError,
                TimeoutError,
            ),
        ):
            return

        super().handle_error(request, client_address)
