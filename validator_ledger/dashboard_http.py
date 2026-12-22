"""Private loopback transport with no request logs, remote assets or browser-side secrets."""
import base64
from contextlib import contextmanager, nullcontext
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
from html import unescape
import os
from pathlib import Path
import secrets
import socket
import tempfile
from time import perf_counter
from urllib.parse import parse_qsl, quote, unquote_plus, urlsplit

from . import practical_forms
from .dashboard import Dashboard, locked_directory, shell
from . import dashboard_problems as problems
from .dashboard_appearance import read_theme, theme_attribute
from .dashboard_html import DASHBOARD_SCRIPTS, PROGRESS_INTEGRITY, TAB_ICON, esc
from .dashboard_profile import InputError, OtherWorkspace

# Fonts shipped with the app, stored as base64 text (see fonts/SOURCES.md). The names are fixed here;
# a request path is only ever looked up in this table, never used to open a file.
SWAP_INTEGRITY = DASHBOARD_SCRIPTS["/page-swap.js"][1]


def page_scripts(page):
    """The pins a page may run. A page that swaps regions in place may receive any dashboard script."""
    if DASHBOARD_SCRIPTS["/page-swap.js"][2] in page:
        return [pin for _, pin, _ in DASHBOARD_SCRIPTS.values()]
    return [pin for _, pin, markup in DASHBOARD_SCRIPTS.values() if markup in page]


FONT_FILES = ("inter-latin", "ibm-plex-mono-latin")
FONTS = {f"/fonts/{name}.woff2": base64.b64decode(Path(__file__).with_name("fonts").joinpath(name + ".woff2.b64").read_text(encoding="ascii"))
         for name in FONT_FILES}
from .evidence import check_text, child, private_root

SETUP_ACTIONS = {"practical-check", "practical-create", "practical-demo", "open"}
# A rejected Monthly ledger save returns to its form with what was typed.

LIMIT = 24 * 1024 * 1024


def screen(body):
    try:
        check_text(body)
    except ValueError:
        raise InputError("The submission contains credential-like material. Remove it before importing.") from None


def unpack(content_type, body):
    screen(body)
    fields, files = {}, {}
    if content_type.split(";")[0] == "application/x-www-form-urlencoded":
        items = parse_qsl(body.decode(), keep_blank_values=True, max_num_fields=300)
    elif content_type.startswith("multipart/form-data;"):
        envelope = b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + body
        message = BytesParser(policy=policy.default).parsebytes(envelope)
        if not message.is_multipart() or message.defects:
            raise InputError("The upload was incomplete. Choose the files and retry.")
        items = []
        for i, part in enumerate(message.iter_parts()):
            if i >= 300 or part.get_content_disposition() != "form-data" or part.is_multipart() or part.defects:
                raise InputError("Invalid upload structure.")
            key = part.get_param("name", header="content-disposition")
            if not isinstance(key, str):
                raise InputError("A form field name is missing.")
            filename = part.get_filename()
            data = part.get_payload(decode=True)
            if filename:
                if Path(filename).name != filename or ":" in filename or "\\" in filename:
                    raise InputError("A file name must not contain a directory path.")
                screen(data)
                files[key if key not in files else f"{key}:{i}"] = (filename, data)
            elif filename is None:
                items.append((key, data.decode("utf-8")))
    else:
        raise InputError("Unsupported form encoding.")
    for key, value in items:
        if key in fields:
            raise InputError("A form field was submitted twice.")
        screen(value.encode())
        fields[key] = value
    return fields, files


class Handler(BaseHTTPRequestHandler):
    server_version = "ValidatorLedger"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def reply(self, status, data=b"", mime="text/html; charset=utf-8", headers=(), *, scripts=()):
        if isinstance(data, str):
            data = data.encode()
        self.sent_status = status
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        # Pages and data are never stored; the bundled fonts never change, so the browser keeps them.
        self.send_header("Cache-Control", "private, max-age=31536000, immutable" if mime == "font/woff2" else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        script_policy = ("script-src " + " ".join(f"'{pin}'" for pin in scripts) + "; ") if scripts else ""
        if PROGRESS_INTEGRITY in scripts or SWAP_INTEGRITY in scripts:
            script_policy += "connect-src 'self'; "
        self.send_header("Content-Security-Policy", script_policy + "default-src 'none'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
                         "img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def local(self):
        port = self.server.server_port
        return self.headers.get("Host", "") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def send_error(self, code, message=None, explain=None):
        self.reply(code, "Invalid local request.")

    def authorized(self):
        host = self.headers.get("Host", "")
        origins = self.headers.get_all("Origin", [])
        if (len(self.headers.get_all("Host", [])) != 1 or not self.local()
                or origins and origins != ["http://" + host]):
            self.reply(403, "Invalid local request.")
            return False
        if self.server.authorization is None:
            return True
        credentials = self.headers.get_all("Authorization", [])
        if len(credentials) != 1 or not hmac.compare_digest(
                credentials[0].encode("latin-1"), self.server.authorization):
            self.reply(401, "Sign in as ledger using the access password from the dashboard home.",
                       headers=[("WWW-Authenticate", 'Basic realm="Validator Ledger"')])
            return False
        return True

    def note(self, kind, status, error, **where):
        """Write one problem-log entry for this request. Never raises."""
        problems.record(self.server.app.home, kind, method=self.command, status=status, error=error, **where)

    def timed(self, handle, where):
        started, self.sent_status = perf_counter(), None
        try:
            handle()
        finally:
            seconds = perf_counter() - started
            if seconds >= problems.SLOW_SECONDS and self.sent_status is not None:
                problems.record(self.server.app.home, "slow", method=self.command, status=self.sent_status,
                                seconds=seconds, **where())

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in DASHBOARD_SCRIPTS or path in {"/retrieval-status", "/dashboard.css", "/logo.svg"} or path.startswith("/fonts/"):
            return self.get()
        self.timed(self.get, where=lambda: dict(page=self.path))

    def do_POST(self):
        self.posted_action = None
        self.timed(self.post, where=lambda: dict(action=self.posted_action))

    def get(self):
        if not self.authorized():
            return
        try:
            url = urlsplit(self.path)
            query = dict(parse_qsl(url.query, max_num_fields=30))
            app = self.server.app
            if url.path in DASHBOARD_SCRIPTS:
                return self.reply(200, DASHBOARD_SCRIPTS[url.path][0], "text/javascript; charset=utf-8")
            if url.path == "/retrieval-status":
                with app.lock:
                    job = app.retrieval_progress
                    status = (dict(job) if job and job["id"] == query.get("job") else {"state": "Finished"})
                return self.reply(200, json.dumps(status), "application/json")
            if url.path == "/favicon.ico":
                # Browsers ask for this on their own; the pages name /logo.svg as their icon, so it is not a problem.
                return self.reply(404, "Not found.")
            if url.path == "/validator-icon":
                icon = app.validator_icon(query.get("id", ""))
                return self.reply(200, *icon) if icon else self.reply(404, "Not found.")
            if url.path == "/logo.svg":
                return self.reply(200, TAB_ICON, "image/svg+xml")
            if url.path.startswith("/fonts/"):
                if url.path not in FONTS:
                    return self.reply(404, "Not found.")
                return self.reply(200, FONTS[url.path], "font/woff2")
            if url.path == "/dashboard.css":
                return self.reply(200, Path(__file__).with_name("dashboard.css").read_bytes(), "text/css")
            if url.path == "/download":
                name, mime, body = app.download(query)
                attachment = "inline" if name.endswith(".html") and mime.startswith("text/html") else "attachment"
                return self.reply(200, body, mime, [("Content-Disposition",
                    f"{attachment}; filename*=UTF-8''{quote(name, safe='')}")])
            if url.path == "/compare":
                # Scenarios is a tab of Your stake; the old address still opens it.
                # Its own view wins: a view in the old address would open another tab.
                kept = "&".join(part for part in url.query.split("&")
                                if part and unquote_plus(part.partition("=")[0]) != "view")
                location = "/stake?view=scenarios" + ("&" + kept if kept else "")
                return self.reply(303, headers=[("Location", location)])
            if url.path in {"/", "/setup"}:
                from .practical_setup_steps import redirect
                with app.lock:
                    location = redirect(url.path, query, app.profile())
                if location:
                    return self.reply(303, headers=[("Location", location)])
            page = app.render(url.path.lstrip("/") or "overview", query)
            check_text(unescape(page).encode())
            scripts = page_scripts(page)
            return self.reply(200, page, scripts=scripts)
        except (BrokenPipeError, ConnectionResetError):
            return
        except InputError as exc:
            return self.problem(esc(str(exc)), 409)
        except (ValueError, KeyError, OSError) as exc:
            self.note("unavailable", 404, exc, page=self.path)
            return self.problem("This page or verified artifact is unavailable.", 404)
        except Exception as exc:
            self.note("error", 500, exc, page=self.path)
            return self.problem("The local view could not be opened. Check the active inputs and regenerate the statement.", 500)

    def problem(self, message, status=400):
        recovery = '<p>Use your browser’s Back button to return to the form.</p>' if self.command == "POST" else ''
        self.reply(status, shell("error", None, '<section class="panel">'
                   '<p role="alert">' + message + '</p>' + recovery
                   + '<div class="actions"><a href="/overview">Open overview</a>'
                     '<a href="/validators">Validators</a></div></section>',
                   theme=theme_attribute(read_theme(self.server.app.home))))

    def rejected(self, fields, message, field, practical_only=False, logged=False):
        """Show a rejected submission again on its own page, with what was typed. False when it has no page.

        logged: this request already wrote its problem-log entry, so a failed redraw adds none."""
        action, app = fields.get("action"), self.server.app
        try:
            if action in SETUP_ACTIONS and not practical_only:
                section, query = "setup", {}
                entered = ({"existing": fields.get("directory", "")} if action == "open" else
                           {key: fields[key] for key in ("name", "vote", "period", "start_month", "end_month", "directory", "replaces")
                            if key in fields})
            else:
                with app.lock:
                    profile = app.profile()
                home = practical_forms.home(action, fields) if profile else None
                if home is None:
                    return False
                (section, query), entered = home, fields
            page = app.render(section, query, error=message, entered=entered, field=field)
            check_text(unescape(page).encode())
        except Exception as exc:
            if not logged:
                self.note("error", 400, exc, action=action)
            return False
        scripts = page_scripts(page)
        self.reply(400, page, scripts=scripts)
        return True

    def post(self):
        if not self.authorized():
            return
        if self.path != "/action":
            return self.reply(403, "Invalid local request.")
        fields = {}
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            if not 0 <= length <= LIMIT:
                return self.problem("Submit at most 24 MiB per import.", 413)
            body = self.rfile.read(length)
            if len(body) != length:
                raise InputError("Incomplete submission.")
            fields, files = unpack(self.headers.get("Content-Type", ""), body)
            self.posted_action = fields.get("action") if isinstance(fields.get("action"), str) else None
            app = self.server.app
            if not hmac.compare_digest(app.token.encode(), fields.get("token", "").encode()):
                return self.reply(403, "Reload the local form and try again.")
            location = app.apply(fields, files)
            return self.reply(303, headers=[("Location", location)])
        except (BrokenPipeError, ConnectionResetError):
            return
        except OtherWorkspace as exc:
            return self.problem(esc(str(exc)))      # its form is not on any page of the open validator
        except InputError as exc:
            return self.rejected(fields, str(exc), exc.field) or self.problem(esc(str(exc)))
        except FileNotFoundError as exc:
            self.note("error", 400, exc, action=self.posted_action)
            return self.problem("A required local file is missing. Check the evidence directory and selected input files.")
        except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
            # Show only known literal engine diagnostics; never echo source responses, user fields, paths or exceptions.
            safe = {"Choose a dedicated owner-only private root (mode 0700)", "Choose a private root outside Git",
                    "Fractional base units", "Invalid currency or decimal amount"}
            message = (str(exc) if str(exc) in safe else
                       "The engine could not verify these inputs. Check the field values and dates, then save again.")
            logged = message != str(exc)
            if logged:
                self.note("error", 400, exc, action=self.posted_action)
            return self.rejected(fields, message, "", practical_only=True, logged=logged) or self.problem(message)
        except Exception as exc:
            self.note("error", 500, exc, action=self.posted_action)
            return self.problem("The local operation could not finish. Check the inputs and retry.", 500)


class Server(ThreadingHTTPServer):
    # On Windows, address reuse would let two programs share a port; claim it exclusively there instead.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, address, handler, *, require_login=True):
        super().__init__(address, handler)
        self.password = secrets.token_urlsafe(32) if require_login else None
        self.authorization = (b"Basic " + base64.b64encode(("ledger:" + self.password).encode())
                              if self.password is not None else None)

    def handle_error(self, request, client_address):
        # Even unexpected exceptions may contain credentials, paths or financial data.
        pass


@contextmanager
def owner_password(home, password):
    path = child(home, "dashboard-access.txt")
    with tempfile.NamedTemporaryFile(dir=home, mode="w", delete=False) as file:
        pending = Path(file.name)
        file.write(password + "\n")
    try:
        os.replace(pending, path)
        yield
    finally:
        pending.unlink(missing_ok=True)
        path.unlink(missing_ok=True)


def serve(home, port, *, require_login=True):
    with locked_directory(private_root(home)):
        app = Dashboard(home)
        try:
            with Server(("127.0.0.1", port), Handler, require_login=require_login) as server:
                server.app = app
                access = owner_password(app.home, server.password) if require_login else nullcontext()
                message = (f"Sign in as ledger with the password in {app.home / 'dashboard-access.txt'}."
                           if require_login else "Login disabled. Access is available on this computer.")
                with access:
                    print(f"{message} Open http://127.0.0.1:{server.server_port}", flush=True)
                    from .keys import startup_lines
                    print("\n".join(startup_lines()), flush=True)
                    server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            app.close()
