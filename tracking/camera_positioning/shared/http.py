"""Small JSON/HTTP helpers shared by both processes."""
import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import urlsplit, parse_qs

def now_ms():
    return time.time_ns() // 1_000_000

def token_file(path):
    value = Path(path).read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", value):
        raise ValueError("Invalid token file")
    return value

def authorized(handler, token):
    return hmac.compare_digest(handler.headers.get("Authorization", "").encode(), ("Bearer " + token).encode())

class BadRequest(ValueError):
    pass

class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32
    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, handler)
    def process_request(self, request, address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise
    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request,address)
        finally:
            self.slots.release()

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()
    def log_message(self, *args):
        pass
    def send_bytes(self, status, data, mime, extra=None):
        try:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            if extra:
                for k,v in extra.items():
                    self.send_header(k,str(v))
            self.end_headers()
            self.wfile.write(data)
        except (OSError, socket.timeout):
            self.close_connection = True
    def json(self, code, body):
        self.send_bytes(code,json.dumps(body,allow_nan=False,separators=(",",":")).encode(),"application/json")
    def read_json(self):
        try:
            n=int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 65536 or self.headers.get_content_type() != "application/json":
                raise ValueError()
            return json.loads(self.rfile.read(n),parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (ValueError,OSError):
            raise BadRequest("invalid_json")
    def route(self):
        return urlsplit(self.path)
    def query(self):
        return parse_qs(self.route().query)
