import json
import socket
import sqlite3
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.service import handler_for as backend_handler
from csi.recording import SessionController
from csi.service import Inference, handler_for as csi_handler, receive
from shared.http import Handler, Server


def run_http(handler, cleanup):
    server = Server(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
    thread.start()

    def stop():
        server.shutdown()
        thread.join(2)
        server.server_close()

    cleanup.callback(stop)
    return f'http://127.0.0.1:{server.server_port}'


def test_dashboard_control_gates_udp_storage(tmp_path):
    from contextlib import ExitStack

    class Camera(Handler):
        def do_GET(self):
            self.json(200, {'status': 'starting', 'records': [], 'image_jpeg': None})

    db_path = tmp_path / 'csi.sqlite3'
    token = 'x' * 64
    state = SessionController(Inference(None), db_path, lambda _: False)
    udp_stop = threading.Event()
    with ExitStack() as cleanup:
        cleanup.callback(state.close)
        camera = run_http(Camera, cleanup)
        csi = run_http(csi_handler(state, token), cleanup)
        backend = run_http(backend_handler(camera, token, csi, True), cleanup)
        receiver = cleanup.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        sender = cleanup.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        receiver.bind(('127.0.0.1', 0))
        receiver.settimeout(.01)
        thread = threading.Thread(target=receive, args=(receiver, state, set(), udp_stop))
        thread.start()

        def stop_udp():
            udp_stop.set()
            thread.join(2)

        cleanup.callback(stop_udp)

        def request(path, action=None, origin=None):
            headers = {'Content-Type': 'application/json'}
            if origin:
                headers['Origin'] = origin
            body = None if action is None else json.dumps({'action': action}).encode()
            req = Request(backend + path, data=body, headers=headers)
            try:
                response = urlopen(req, timeout=2)
            except HTTPError as exc:
                response = exc
            with response:
                return response.code, json.load(response)

        def await_count(count):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                snap = request('/combined')[1]
                if snap['recording']['packets'] == count:
                    return
            raise AssertionError(f'did not receive {count} packets')

        sender.sendto(b'before', receiver.getsockname())
        idle = request('/combined')[1]
        assert idle['csi']['status'] == 'idle' and idle['fusion']['status'] == 'csi_idle'
        assert idle['recording']['active'] is False and not db_path.exists()
        assert request('/recording', 'start', 'http://nonlocal.invalid')[0] == 403
        assert request('/recording', 'invalid')[0] == 400
        code, data = request('/recording', 'start')
        assert code == 200 and data['recording']['active'] is True
        session = data['recording']['session_id']
        assert request('/combined')[1]['csi']['status'] == 'model_missing'
        sender.sendto(b'during', receiver.getsockname())
        await_count(1)
        code, data = request('/recording', 'stop')
        assert code == 200 and data['recording']['active'] is False
        assert data['recording']['ended_at_ms'] >= data['recording']['started_at_ms']
        sender.sendto(b'after', receiver.getsockname())
        assert request('/combined')[1]['fusion']['position'] is None
        assert request('/recording', 'stop')[1]['recording']['packets'] == 1
        with sqlite3.connect(db_path) as db:
            assert db.execute('SELECT session_id, payload FROM packets').fetchall() == [(session, b'during')]
