"""Localhost-only backend. No user login; AI transport auth is automatic."""
import json
import logging
import os
import re
import sqlite3
import threading
from contextlib import ExitStack
from pathlib import Path
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from backend.csi_store import Store
from backend.fusion import combine
from shared.http import Server, Handler, authorized, now_ms, token_file

READ_PATHS={"/health","/latest","/data","/view","/tracking.jpg","/raw","/raw.jpg"}
ROOT=Path(__file__).resolve().parent
LOG=logging.getLogger(__name__)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def store_handler(store, token):
    routes={"/internal/csi/start": store.start, "/internal/csi/batch": store.batch}

    class StoreHandler(Handler):
        def do_POST(self):
            if not authorized(self,token):
                return self.json(401,{"error":"unauthorized"})
            operation=routes.get(self.route().path)
            if operation is None:
                return self.json(404,{"error":"not_found"})
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=256*1024 or self.headers.get_content_type()!="application/json":
                    raise ValueError("invalid body")
                payload=self.rfile.read(size)
                if len(payload)!=size:
                    raise ValueError("incomplete body")
                return self.json(200,operation(json.loads(payload)))
            except (ValueError,OSError,RecursionError):
                return self.json(400,{"error":"invalid_csi_batch"})
            except sqlite3.Error:
                LOG.exception("CSI SQLite write failed")
                return self.json(503,{"error":"csi_storage_failed"})

    return StoreHandler

def handler_for(ai_url,ai_token,csi_url=None,shared_frame=False):
    opener=build_opener(ProxyHandler({}),NoRedirect())

    def read_live(url, path, timeout, limit, body=None, accept_unavailable=False):
        req=Request(url.rstrip("/")+path,data=body,
                    headers={"Authorization":"Bearer "+ai_token,"Content-Type":"application/json"})
        try:
            response=opener.open(req,timeout=timeout)
        except HTTPError as exc:
            if not accept_unavailable or exc.code!=503:
                exc.close()
                raise
            response=exc
        with response:
            data=response.read(limit+1)
        if len(data)>limit:
            raise ValueError("upstream response too large")
        def invalid_constant(value):
            raise ValueError(f"invalid JSON constant: {value}")
        body=json.loads(data,parse_constant=invalid_constant)
        if not isinstance(body,dict):
            raise ValueError("upstream response must be an object")
        return body

    class BackendHandler(Handler):
        def allowed(self):
            # Compose publishes only on host loopback. A local Host check also
            # blocks browser DNS rebinding. Do not expose this service to LAN.
            host=self.headers.get("Host","").lower()
            if not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?",host):
                self.json(403,{"error":"local_access_only"})
                return False
            origin=self.headers.get("Origin")
            if (origin and origin!=f"http://{host}") or self.headers.get("Sec-Fetch-Site")=="cross-site":
                self.json(403,{"error":"cross_origin_denied"})
                return False
            return True
        def proxy(self,path,body=None):
            headers={"Authorization":"Bearer "+ai_token}
            if body is not None:
                headers["Content-Type"]="application/json"
            req=Request(ai_url.rstrip("/")+path,data=body,headers=headers,method="POST" if body is not None else "GET")
            try:
                try:
                    res=opener.open(req,timeout=4)
                except HTTPError as e:
                    res=e
                with res:
                    data=res.read(12*1024*1024+1)
                    if len(data)>12*1024*1024:
                        return self.json(502,{"error":"ai_response_too_large"})
                    extra={k:res.headers[k] for k in ("X-Frame-Id","X-Captured-At","X-Run-Id") if k in res.headers}
                    if res.status in (401,403):
                        return self.json(502,{"error":"ai_auth_failed"})
                    return self.send_bytes(res.status,data,res.headers.get("Content-Type","application/json"),extra)
            except (OSError,URLError,TimeoutError):
                return self.json(503,{"error":"ai_unavailable","status":"source_lost","records":[]})
        def do_GET(self):
            if not self.allowed():
                return
            path=self.route().path
            if path in ("/","/tracking"):
                return self.send_bytes(200,(ROOT/"index.html").read_bytes(),"text/html; charset=utf-8",
                    {"Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"})
            if path in ("/app.js","/style.css"):
                return self.send_bytes(200,(ROOT/path[1:]).read_bytes(),"text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8")
            if path=="/api/csi/boards":
                if not csi_url:
                    return self.json(503,{"error":"csi_disabled","both_online":None,"boards":[]})
                try:
                    boards=read_live(csi_url,"/boards",.5,16384)
                except (OSError,ValueError,RecursionError):
                    return self.json(503,{"error":"csi_unavailable","both_online":None,"boards":[]})
                return self.json(200,boards)
            if path=="/combined":
                try:
                    after=int(self.query().get("after_frame_id",["-1"])[0])
                    if not -1<=after<=2**63-1:
                        raise ValueError()
                except ValueError:
                    return self.json(400,{"error":"invalid_query"})
                try:
                    camera=read_live(ai_url,f"/view?after_frame_id={after}",2,12*1024*1024)
                    if not isinstance(camera.get("status"),str):
                        raise ValueError("missing camera status")
                except (OSError,ValueError,RecursionError):
                    camera={"status":"camera_unavailable","records":[],"image_jpeg":None}
                csi={"status":"disabled"}
                if csi_url:
                    try:
                        csi=read_live(csi_url,"/latest",.5,16384,accept_unavailable=True)
                    except (OSError,ValueError,RecursionError):
                        csi={"status":"source_unavailable"}
                return self.json(200,combine(camera,csi,now_ms(),shared_frame))
            if path not in READ_PATHS:
                return self.json(404,{"error":"not_found"})
            return self.proxy(path+("?" + self.route().query if self.route().query else ""))
        def do_POST(self):
            if not self.allowed():
                return
            path=self.route().path
            if path not in ("/calibration","/recording"):
                return self.json(404,{"error":"not_found"})
            try:
                body=self.read_json()
                if path=="/recording" and (not isinstance(body,dict) or set(body)!={"action"}
                        or body["action"] not in ("start","stop")):
                    return self.json(400,{"error":"invalid_action"})
                data=json.dumps(body,allow_nan=False).encode()
            except (ValueError,TypeError):
                return self.json(400,{"error":"invalid_json"})
            if path=="/recording":
                if not csi_url:
                    return self.json(503,{"error":"csi_disabled","recording":None})
                try:
                    reply=read_live(csi_url,"/recording",3,16384,data,accept_unavailable=True)
                except (OSError,ValueError,RecursionError):
                    return self.json(503,{"error":"csi_unavailable","recording":None})
                recording=reply.get("recording")
                if not isinstance(recording,dict):
                    return self.json(503,{"error":"invalid_csi_response","recording":None})
                if reply.get("error"):
                    return self.json(503,{"error":"recording_failed","recording":recording})
                return self.json(200,{"recording":recording})
            return self.proxy("/calibration",data)
    return BackendHandler

def main():
    ai_token=token_file(os.environ["AI_TOKEN_FILE"])
    bind=os.getenv("BACKEND_BIND","127.0.0.1")
    # 0.0.0.0 is used only inside the Docker container, never a native host.
    if bind!="127.0.0.1" and not (bind=="0.0.0.0" and Path("/.dockerenv").exists()):
        raise SystemExit("Backend must be local-only (Docker loopback port mapping or native localhost)")
    csi_url=os.getenv("CSI_URL")
    with ExitStack() as stack:
        srv=stack.enter_context(Server((bind,int(os.getenv("BACKEND_PORT","28765"))),
                                handler_for(os.getenv("AI_URL","http://127.0.0.1:8001"),ai_token,
                                            csi_url,os.getenv("CSI_SHARED_FRAME")=="1")))
        if csi_url:
            store=Store(os.getenv("CSI_DB_PATH","results/csi.sqlite3"))
            internal=stack.enter_context(Server((bind,int(os.getenv("BACKEND_CSI_STORE_PORT","8003"))),
                                                store_handler(store,ai_token)))
            thread=threading.Thread(target=internal.serve_forever,kwargs={"poll_interval":.1},daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(internal.shutdown)
        print("Backend ready",flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__=="__main__":
    main()
