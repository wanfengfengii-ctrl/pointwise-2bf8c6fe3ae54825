import http.client
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

from tests.fixture import LineCase


@contextmanager
def relay_peer(line, caller, drop_reply):
    "Drop selected upstream responses after reading them. Record method, path and status."
    peer = {"desk": "station", "station": "desk"}[caller]
    upstream = line.addresses[peer]
    caller_server = line.running[caller][0]
    original_peer = caller_server.peer
    discarded = []

    class RelayHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def forward(self):
            length = int(self.headers.get("Content-Length", "0"))
            payload = self.rfile.read(length) if length else None
            headers = {name: value for name, value in self.headers.items()
                       if name.lower() not in {"host", "connection", "proxy-connection"}}
            with closing(http.client.HTTPConnection(*upstream, timeout=5)) as conn:
                conn.request(self.command, self.path, body=payload, headers=headers)
                with conn.getresponse() as reply:
                    body = reply.read()
                    status = reply.status
                    content_type = reply.getheader("Content-Type", "application/octet-stream")
            if drop_reply(self.command, self.path, status):
                discarded.append((self.command, self.path, status))
                self.close_connection = True
                return
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = forward
        do_POST = forward

    with ThreadingHTTPServer(("127.0.0.1", 0), RelayHandler) as relay:
        thread = Thread(target=relay.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            caller_server.peer = f"http://127.0.0.1:{relay.server_port}"
            yield discarded
        finally:
            caller_server.peer = original_peer
            relay.shutdown()
            thread.join()


class PeerReplyTests(LineCase):
    def test_discarded_reply_is_not_empty_impressions(self):
        edition, work, _ = self.loaded_order(("A", "B"), tray="transport")
        self.back(work["order"], 1, "transport-a")

        def drop(method, path, status):
            return method == "GET" and urlsplit(path).path == "/impressions" and status == 200

        with relay_peer(self.line, "desk", drop) as discarded:
            unavailable = self.finish(edition, ["transport"], status=503)
            self.assertNotIn("missing", unavailable)
            order = work["order"]
            self.assertEqual(discarded, [("GET", f"/impressions?order={order}", 200)])
        self.assertEqual(self.finish(edition, ["transport"], status=409)["missing"], ["B"])
