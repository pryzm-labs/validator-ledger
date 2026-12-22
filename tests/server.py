"""A local dashboard server for tests, driven through its real HTML forms."""
from contextlib import contextmanager
from html.parser import HTMLParser
from http.client import HTTPConnection
import socket
from threading import Thread
from urllib.parse import urlencode

from validator_ledger.dashboard import Dashboard
from validator_ledger.dashboard_http import Handler, Server


class Forms(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.actions = {}
        self.current = None
        self.feed(source.decode())

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form" and values.get("method") == "post":
            self.current = {}
        if tag == "input" and self.current is not None and values.get("type") == "hidden":
            self.current[values["name"]] = values.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form" and self.current is not None:
            self.actions[self.current["action"]] = self.current
            self.current = None


def connected(port):
    """A connection to the test server. A local firewall can stall one in a thousand; nothing is sent yet, so try again."""
    for wait in (.5, .5, 1, 1, 1, 2, 2, 4):
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=wait)
            break
        except TimeoutError:
            continue
        except socket.timeout:      # a separate class before Python 3.10
            continue
    else:
        sock = socket.create_connection(("127.0.0.1", port), timeout=30)
    sock.settimeout(30)
    return sock


class Browser:
    def __init__(self, server):
        self.server = server
        self.authorization = server.authorization.decode() if server.authorization is not None else None

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        try:
            conn.sock = connected(self.server.server_port)
            headers = dict(headers or {})
            if self.authorization:
                headers.setdefault("Authorization", self.authorization)
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def get(self, path):
        code, body = self.request("GET", path)
        assert code == 200, (path, code)
        return body

    def post(self, url, action, changes=None, uploads=(), expected=303):
        fields = {**Forms(self.get(url)).actions[action], **(changes or {})}
        origin = "http://127.0.0.1:" + str(self.server.server_port)
        if uploads:
            boundary = "LedgerDashboardFixture"
            parts = []
            for key, value in fields.items():
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
            for key, name, data in uploads:
                header = f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{name}"\r\n\r\n'
                parts.append(header.encode() + data + b"\r\n")
            body = b"".join(parts) + f"--{boundary}--\r\n".encode()
            mime = "multipart/form-data; boundary=" + boundary
        else:
            body, mime = urlencode(fields), "application/x-www-form-urlencoded"
        status, response = self.request("POST", "/action", body, {"Content-Type": mime, "Origin": origin})
        assert status == expected, response.decode()
        return response


@contextmanager
def local_server(home, *, require_login=True):
    app = Dashboard(home)
    with Server(("127.0.0.1", 0), Handler, require_login=require_login) as server:
        server.app = app
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})      # shutdown waits one poll
        thread.start()
        try:
            yield Browser(server)
        finally:
            server.shutdown()
            thread.join()
            app.close()
