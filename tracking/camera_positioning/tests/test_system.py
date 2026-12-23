import base64
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from unittest.mock import patch
from contextlib import closing

import numpy as np
from ai.geometry import Geometry
from ai.state import State
from ai.worker import foot_point
from ai.service import handler_for as ai_handler
from backend.service import handler_for as backend_handler
from shared.http import Server, now_ms

PTS=[[15,10],[85,10],[95,90],[5,90]]
AI="a"*64; READER="b"*64; ADMIN="c"*64
JPEG=b"\xff\xd8simulated-jpeg\xff\xd9"

class GeometryTests(unittest.TestCase):
    def test_anchors(self):
        g=Geometry([100,100],PTS,4,3,"cal")
        for p,xy in zip(PTS,[[0,0],[4,0],[4,3],[0,3]]):
            np.testing.assert_allclose(g.project(*p),xy,atol=1e-6)
    def test_outside(self):
        self.assertIsNone(Geometry([100,100],PTS,4,4,"cal").project(0,0))
    def test_rectangle_center(self):
        g=Geometry([100,100],[[10,10],[90,10],[90,90],[10,90]],4,6,"cal")
        np.testing.assert_allclose(g.project(50,50),[2,3])
    def test_invalid_points(self):
        for points in ([PTS[0],PTS[2],PTS[1],PTS[3]], [[1,1]]*4, [[-1,1],*PTS[1:]], [[float("nan"),1],*PTS[1:]]):
            with self.assertRaises(ValueError):Geometry([100,100],points,4,4,"cal")
    def test_invalid_dimensions(self):
        for w in (0,-1,float("inf"),True):
            with self.assertRaises(ValueError):Geometry([100,100],PTS,w,4,"cal")
    def test_modes(self):
        self.assertEqual(foot_point((10,20,30,60),"bottom"),(20,60))
        self.assertEqual(foot_point((10,20,30,60),"center"),(20,40))
        self.assertEqual(foot_point((10,20,30,60),"ankles",[[16,55,.9],[25,57,.8]]),(20.5,56))
        self.assertIsNone(foot_point((10,20,30,60),"ankles",[[16,55,.3],[25,57,.8]]))

class StateFixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=Path(self.tmp.name)
        self.s=State(root/"results",root/"state/calibration.json")
        self.epoch=self.s.new_source()
        self.s.raw_frame(np.zeros((100,100,3),dtype=np.uint8),self.epoch)
    def tearDown(self):
        self.tmp.cleanup()
    def calib(self):
        return self.s.calibrate(dict(run_id=self.s.run_id,source_epoch=self.epoch,image_size=[100,100],
                                     points=PTS,width_m=4,depth_m=4))
    def publish(self,obs=None,status=None):
        self.s.raw_frame(np.zeros((100,100,3),dtype=np.uint8),self.epoch)
        raw,geom=self.s.next_frame(-1)
        with closing(self.s.connect()) as db:
            return self.s.publish(db,raw,geom,obs or [],JPEG,status or ("running" if geom else "uncalibrated"))

class StateTests(StateFixture):
    def test_uncalibrated_image(self):
        self.publish()
        self.assertEqual(self.s.snapshot()["status"],"uncalibrated")
        self.assertEqual(base64.b64decode(self.s.view(-1,0)["image_jpeg"]),JPEG)
        self.assertEqual(self.s.snapshot()["records"],[])
    def test_same_frame(self):
        self.calib();self.publish([{"xy":(1.,2.),"track_id":1}])
        view=self.s.view(-1,0)
        self.assertEqual(view["records"][0]["frame_id"],view["frame_id"])
        self.assertEqual(view["records"][0]["captured_at"],view["captured_at"])
        self.assertEqual(self.s.view(view["frame_id"],0)["unchanged"],True)
    def test_empty_clears_point(self):
        self.calib();self.publish([{"xy":(1.,2.),"track_id":1}]);self.publish()
        self.assertEqual(self.s.snapshot()["records"],[])
        self.assertEqual(len(self.s.history(0,10)["records"]),1)
    def test_untagged_rejected(self):
        self.calib();self.publish([{"xy":(1.,2.),"track_id":None}])
        self.assertEqual(self.s.snapshot()["records"],[])
    def test_source_lost(self):
        self.calib();self.publish([{"xy":(1.,2.),"track_id":1}]);self.s.lost()
        self.assertEqual(self.s.snapshot()["status"],"source_lost")
        self.assertIsNone(self.s.image())
        self.assertEqual(self.s.snapshot()["records"],[])
    def test_stale(self):
        self.calib();self.publish([{"xy":(1.,2.),"track_id":1}])
        with patch("ai.state.now_ms",return_value=now_ms()+5000):
            self.assertEqual(self.s.snapshot()["status"],"stale")
            self.assertIsNone(self.s.image())
    def test_recalibration_discards_inflight(self):
        self.calib();raw,geom=self.s.next_frame(-1);self.calib()
        with closing(self.s.connect()) as db:
            self.assertFalse(self.s.publish(db,raw,geom,[],JPEG,"running"))
    def test_reconnect_discards_inflight(self):
        self.calib();raw,geom=self.s.next_frame(-1)
        self.epoch=self.s.new_source()
        self.s.raw_frame(np.zeros((100,100,3),dtype=np.uint8),self.epoch)
        with closing(self.s.connect()) as db:
            self.assertFalse(self.s.publish(db,raw,geom,[],JPEG,"running"))
    def test_pagination_and_calibration_ids(self):
        one=self.calib();self.publish([{"xy":(1.,2.),"track_id":1}])
        two=self.calib();self.publish([{"xy":(2.,3.),"track_id":2}])
        page=self.s.history(0,1);self.assertTrue(page["has_more"])
        self.assertEqual(page["records"][0]["calibration_id"],one["calibration_id"])
        self.assertEqual(self.s.history(page["next_after_id"],5)["records"][0]["calibration_id"],two["calibration_id"])
        self.assertTrue(self.s.calibration_file.is_file())
    def test_reject_wrong_source(self):
        self.s.new_source()
        with self.assertRaises(ValueError):self.calib()

class HTTPTests(StateFixture):
    """Integration tests run real TCP HTTP between two distinct service servers."""
    def setUp(self):
        super().setUp()
        self.ai=Server(("127.0.0.1",0),ai_handler(self.s,AI))
        self.backend=Server(("127.0.0.1",0),backend_handler(f"http://127.0.0.1:{self.ai.server_port}",AI))
        self.threads=[]
        for srv in (self.ai,self.backend):
            th=threading.Thread(target=srv.serve_forever,kwargs={"poll_interval":.02},daemon=True)
            th.start();self.threads.append(th)
    def tearDown(self):
        for srv in (self.backend,self.ai):
            srv.shutdown();srv.server_close()
        for th in self.threads:th.join(1)
        super().tearDown()
    def request(self,path,token=None,body=None,server=None,extra=None):
        srv=server or self.backend
        headers=dict(extra or {})
        if token:headers["Authorization"]="Bearer "+token
        data=None
        if body is not None:
            headers["Content-Type"]="application/json";data=json.dumps(body).encode()
        req=Request(f"http://127.0.0.1:{srv.server_port}"+path,headers=headers,data=data)
        try:res=urlopen(req,timeout=2)
        except HTTPError as e:res=e
        with res:return res.status,res.headers,res.read()
    def test_local_no_login(self):
        self.assertEqual(self.request("/latest")[0],200)
        code,headers,page=self.request("/tracking")
        self.assertEqual(code,200)
        self.assertNotIn(b'id="token"',page)
        self.assertEqual(self.request("/latest",server=self.ai)[0],401)
        self.assertEqual(self.request("/latest",AI,server=self.ai)[0],200)
    def test_local_calibration_no_login(self):
        payload=dict(run_id=self.s.run_id,source_epoch=self.epoch,image_size=[100,100],points=PTS,width_m=4,depth_m=4)
        self.assertEqual(self.request("/calibration",body=payload)[0],200)
    def test_cross_origin_denied(self):
        payload=dict(run_id=self.s.run_id,source_epoch=self.epoch,image_size=[100,100],points=PTS,width_m=4,depth_m=4)
        self.assertEqual(self.request("/calibration",body=payload,extra={"Origin":"http://example.com"})[0],403)
        self.assertEqual(self.request("/latest",extra={"Sec-Fetch-Site":"cross-site"})[0],403)
    def test_image_and_coords(self):
        self.calib();self.publish([{"xy":(1.,2.),"track_id":1}])
        code,headers,jpeg=self.request("/tracking.jpg")
        self.assertEqual(code,200);self.assertEqual(jpeg,JPEG)
        state=json.loads(self.request("/latest")[2])
        self.assertEqual(str(state["frame_id"]),headers["X-Frame-Id"])
        self.assertEqual(state["captured_at"],headers["X-Captured-At"])
        self.assertEqual(json.loads(self.request("/view")[2])["records"],state["records"])
    def test_bad_query(self):
        self.assertEqual(self.request("/data?limit=0")[0],400)
        self.assertEqual(self.request("/view?after_frame_id=x")[0],400)
    def test_no_camera_http(self):
        self.s.lost()
        state=json.loads(self.request("/view")[2])
        self.assertEqual(state["records"],[]);self.assertIsNone(state["image_jpeg"])
        self.assertEqual(self.request("/tracking.jpg")[0],503)
    def test_nonlocal_host_rejected(self):
        self.assertEqual(self.request("/latest",extra={"Host":"example.com"})[0],403)
        self.assertEqual(self.request("/latest",extra={"Host":"localhost:28766"})[0],200)

if __name__=="__main__":unittest.main()
