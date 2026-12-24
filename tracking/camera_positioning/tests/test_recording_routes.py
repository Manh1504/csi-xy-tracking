import json
import socket
import sqlite3
import threading
import time
from contextlib import ExitStack, closing
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.csi_store import Store
from backend.service import handler_for as backend_handler, store_handler
from csi.recording import RemoteStore, SessionController
from csi.service import Inference, handler_for as csi_handler, receive
from shared.http import Handler, Server
from test_csi_recording import packet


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
    class Camera(Handler):
        def do_GET(self):
            self.json(200, {'status': 'starting', 'records': [], 'image_jpeg': None})

    db_path = tmp_path / 'csi.sqlite3'
    token = 'x' * 64
    udp_stop = threading.Event()
    with ExitStack() as cleanup:
        storage = run_http(store_handler(Store(db_path), token), cleanup)
        state = SessionController(Inference(None), RemoteStore(storage, token))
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

        def await_condition(condition):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if condition():
                    return
                time.sleep(.01)
            raise AssertionError('timed out waiting for CSI update')

        assert request('/api/csi/boards')[1]['both_online'] is False
        sender.sendto(packet(1, 0), receiver.getsockname())
        sender.sendto(packet(2, 0), receiver.getsockname())
        await_condition(lambda: request('/api/csi/boards')[1]['both_online'])
        boards = request('/api/csi/boards')[1]['boards']
        assert [(b['board_id'], b['packets'], b['usable_packets']) for b in boards] == [(1, 1, 1), (2, 1, 1)]
        idle = request('/combined')[1]
        assert idle['csi']['status'] == 'idle' and idle['fusion']['status'] == 'csi_idle'
        assert idle['recording']['active'] is False and not db_path.exists()
        assert request('/recording', 'start', 'http://nonlocal.invalid')[0] == 403
        assert request('/recording', 'invalid')[0] == 400
        code, data = request('/recording', 'start')
        assert code == 200 and data['recording']['active'] is True
        session = data['recording']['session_id']
        assert request('/combined')[1]['csi']['status'] == 'model_missing'
        raw = packet(1, 1)
        sender.sendto(raw, receiver.getsockname())
        await_condition(lambda: request('/combined')[1]['recording']['packets'] == 1)
        code, data = request('/recording', 'stop')
        assert code == 200 and data['recording']['active'] is False
        assert data['recording']['ended_at_ms'] >= data['recording']['started_at_ms']
        sender.sendto(b'after', receiver.getsockname())
        assert request('/combined')[1]['fusion']['position'] is None
        assert request('/recording', 'stop')[1]['recording']['packets'] == 1
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute('SELECT session_id, payload, board_id, subcarrier_iq FROM packets').fetchall() == [
                (session, raw, 1, raw[-128:])]
            assert db.execute('SELECT ingested_at_ns >= received_at_ns FROM packets').fetchall() == [(1,)]
            assert db.execute('SELECT count(*) FROM predictions').fetchone() == (0,)


def test_backend_stores_each_fresh_prediction_once(tmp_path):
    class Predictor(Inference):
        def __init__(self):
            super().__init__(None)
            self.calls = 0

        def update(self, now):
            self.calls += 1
            return dict(timestamp_ms=123456, x_m=1.25, y_m=2.5) if self.calls == 1 else None

    db_path = tmp_path / 'csi.sqlite3'
    token = 'x' * 64
    with ExitStack() as cleanup:
        storage = run_http(store_handler(Store(db_path), token), cleanup)
        req = Request(storage + '/internal/csi/start', data=b'{}', headers={'Content-Type': 'application/json'})
        try:
            urlopen(req, timeout=2).close()
        except HTTPError as exc:
            assert exc.code == 401
            exc.close()
        else:
            raise AssertionError('private storage allowed a request without a token')
        state = SessionController(Predictor(), RemoteStore(storage, token))
        cleanup.callback(state.close)
        session = state.change('start')['session_id']
        state.update(time.monotonic())
        state.update(time.monotonic())
        assert state.change('stop')['error'] is None
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute('SELECT session_id,timestamp_ms,x_m,y_m FROM predictions').fetchall() == [
                (session, 123456, 1.25, 2.5)]
