"""Request pacing for the public api.jpool.one host."""

from threading import Lock
from time import monotonic, sleep


CHALLENGE = "JPool returned an anti-bot challenge"
RATE_LIMIT = "JPool returned HTTP 429"
MISSING = "JPool returned three consecutive HTTP 404 responses"
PAUSE_SECONDS = 1
CHALLENGE_COOLDOWN = 4 * 60 * 60
SHORT_COOLDOWN = 5 * 60


def challenged(body):
    head = body[:4096].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html")) and b"<title>crowdsec captcha</title>" in head


class Deferred(Exception):
    """The request was not sent during a JPool cooldown."""


class PublicRequests:
    def __init__(self):
        self.lock = Lock()
        self.next_request = 0
        self.paused_until = 0
        self.reason = ""
        self.not_found = 0

    def read(self, url, transport):
        with self.lock:
            now = monotonic()
            if now < self.paused_until:
                raise Deferred(self.reason)
            if now < self.next_request:
                sleep(self.next_request - now)
            try:
                status, body = transport(url)
            finally:
                self.next_request = monotonic() + PAUSE_SECONDS
            self.not_found = self.not_found + 1 if status == 404 else 0
            if challenged(body):
                self.reason, cooldown = CHALLENGE, CHALLENGE_COOLDOWN
            elif status == 429:
                self.reason, cooldown = RATE_LIMIT, SHORT_COOLDOWN
            elif self.not_found >= 3:
                self.reason, cooldown = MISSING, SHORT_COOLDOWN
            else:
                return status, body
            self.paused_until = monotonic() + cooldown
            self.not_found = 0
            return status, body


public_requests = PublicRequests()
