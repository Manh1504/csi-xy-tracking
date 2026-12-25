import unittest
from ai.activity import Activity, posture_from_pose, partial_pose_hint
from ai.geometry import Geometry
from test_system import StateFixture
import test_system
from audit_api import audit
from shared.http import now_ms
from unittest.mock import patch

def pose(sitting=False):
    p=[[0.,0.,0.] for _ in range(17)]
    for (s,h,k,a),x in [((5,11,13,15),10),((6,12,14,16),18)]:
        p[s]=[x,10,.9];p[h]=[x,30,.9]
        p[k]=[x+20,30,.9] if sitting else [x,50,.9]
        p[a]=[x+20,50,.9] if sitting else [x,70,.9]
    return p

def ob(xy=(1.,1.),label="standing",reason="",source="ankles",tid=1):
    return dict(track_id=tid,xy=xy,pose_label=label,reason=reason,position_source=source)

class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.g=Geometry([100,100],[[10,10],[90,10],[90,90],[10,90]],4,4,"test")
        self.a=Activity()
    def test_posture(self):
        self.assertEqual(posture_from_pose(pose()),"standing")
        self.assertEqual(posture_from_pose(pose(True)),"sitting")
    def test_hidden_or_ambiguous(self):
        p=pose(True);p[15][2]=p[16][2]=.2
        self.assertEqual(posture_from_pose(p),"unknown")
        self.assertEqual(partial_pose_hint(p),"possibly_sitting")
        self.assertEqual(posture_from_pose(None),"unknown")
        p=pose();p[5]=p[11].copy();p[6]=p[12].copy()
        self.assertEqual(posture_from_pose(p),"unknown")
    def test_motion_and_stabilization(self):
        for i in range(6):
            o=ob((1+i*.12,1.))
            self.assertEqual(self.a.update([o],1000+i*100,self.g),[])
        self.assertEqual(o["posture"],"standing")
        self.assertEqual(o["motion"],"walking")
        for i in range(11):
            o=ob((1.6,1.))
            self.a.update([o],1600+i*100,self.g)
        self.assertEqual(o["motion"],"stationary")
    def test_seated(self):
        for i in range(6):
            o=ob(label="sitting");self.a.update([o],1000+i*100,self.g)
        self.assertEqual((o["posture"],o["motion"]),("sitting","stationary"))
    def test_posture_display_hold_and_expiry(self):
        for ts in (1000,1100,1200):
            o=ob(None,"sitting","ankles hidden");self.a.update([o],ts,self.g)
        self.assertEqual((o["posture"],o["display_posture"],o["posture_display_source"]),
                         ("sitting","sitting","observed"))
        for ts in (1250,1500,1900):
            o=ob(None,"unknown","ankles hidden");self.a.update([o],ts,self.g)
            self.assertEqual((o["posture"],o["display_posture"],o["posture_display_source"]),
                             ("unknown","sitting","held"))
            self.assertEqual(o["posture_display_observed_at_ms"],1200)
            self.assertIsNone(o["xy"])
        o=ob(None,"unknown","ankles hidden");self.a.update([o],1901,self.g)
        self.assertEqual((o["posture"],o["display_posture"]),("unknown","unknown"))
    def test_hold_does_not_override_contradiction_or_other_track(self):
        for ts in (1000,1100,1200):
            o=ob(None,"sitting","ankles hidden");self.a.update([o],ts,self.g)
        other=ob(None,"unknown","ankles hidden",tid=2)
        o=ob(None,"standing","ankles hidden")
        self.a.update([o,other],1250,self.g)
        self.assertEqual(o["display_posture"],"unknown")
        self.assertEqual(other["display_posture"],"unknown")
        o=ob(None,"unknown","ankles hidden");self.a.update([o],1300,self.g)
        self.assertEqual(o["display_posture"],"unknown")
    def test_hold_can_bridge_reacquisition_without_becoming_measurement(self):
        for ts in (1000,1100,1200):
            o=ob(None,"sitting","ankles hidden");self.a.update([o],ts,self.g)
        self.a.update([ob(None,"unknown","ankles hidden")],1250,self.g)
        for ts in (1300,1400):
            o=ob(None,"sitting","ankles hidden");self.a.update([o],ts,self.g)
            self.assertEqual((o["posture"],o["display_posture"]),("unknown","sitting"))
        o=ob(None,"sitting","ankles hidden");self.a.update([o],1500,self.g)
        self.assertEqual((o["posture"],o["posture_display_source"]),("sitting","observed"))
    def test_weak_ankle_sitting_regression(self):
        # Both knees and hips clearly bend; ankles are visible only weakly.
        p=pose(True);p[15][2]=.48;p[16][2]=.39
        self.assertEqual(posture_from_pose(p),"sitting")
    def test_ambiguous_pose_can_have_motion(self):
        for i in range(6):
            o=ob((1+i*.1,1.),label="unknown"); self.a.update([o],1000+i*100,self.g)
        self.assertEqual((o["posture"],o["motion"]),("unknown","moving"))
    def test_prediction_bounded(self):
        for i in range(6):
            o=ob((1+i*.1,1.));self.a.update([o],1000+i*100,self.g)
        hidden=ob(None,"unknown","ankles hidden")
        p=self.a.update([hidden],1700,self.g)
        self.assertEqual(len(p),1); self.assertAlmostEqual(p[0]["x_m"],1.7)
        self.assertEqual(p[0]["position_source"],"prediction")
        self.assertEqual(hidden["posture"],"unknown")
        self.assertEqual(self.a.update([],2101,self.g),[])
    def test_outside_and_bbox_no_prediction(self):
        self.a.update([ob()],1000,self.g)
        self.a.update([ob(None,reason="outside ROI")],1100,self.g)
        self.assertEqual(self.a.update([],1200,self.g),[])
        self.a.update([ob(source="bbox_bottom")],1300,self.g)
        self.assertEqual(self.a.update([],1400,self.g),[])
    def test_no_prediction_outside_world(self):
        for i in range(6):
            self.a.update([ob((3.4+i*.1,1.))],1000+i*100,self.g)
        self.assertEqual(self.a.update([],1800,self.g),[])
    def test_jump_not_walk(self):
        for i in range(6):
            o=ob((.2 if i<5 else 3.8,1.))
            self.a.update([o],1000+i*100,self.g)
        self.assertEqual(o["motion"],"unknown")

class PredictionStateTests(StateFixture):
    def test_separate_prediction_and_observation(self):
        self.calib()
        self.publish([dict(ob(),posture="sitting",motion="stationary")])
        r=self.s.snapshot()["records"][0]
        self.assertEqual(r["posture"],"sitting")
        self.assertEqual(self.s.history(0,5)["records"][0]["position_source"],"ankles")
        from contextlib import closing
        raw,geom=self.s.next_frame(-1)
        with closing(self.s.connect()) as db:
            self.s.publish(db,raw,geom,[],b"jpeg","running",predicted=[{"track_id":1,"x_m":1,"y_m":1,"position_source":"prediction","last_observed_at_ms":now_ms()}])
        snap=self.s.snapshot()
        self.assertEqual(snap["records"],[])
        self.assertEqual(len(snap["predicted_tracks"]),1)
        self.assertEqual(len(self.s.history(0,5)["records"]),1)
        with patch("ai.state.now_ms",return_value=now_ms()+700):
            self.assertEqual(self.s.snapshot()["predicted_tracks"],[])
        self.s.lost()
        self.assertEqual(self.s.snapshot()["predicted_tracks"],[])
        self.assertEqual(self.s.snapshot()["people"],[])
    def test_held_posture_is_not_written_to_records(self):
        self.calib()
        observed_at=now_ms()
        self.publish([dict(ob(label="unknown"),posture="unknown",motion="unknown",
                           display_posture="sitting",posture_display_source="held",
                           posture_display_observed_at_ms=observed_at)])
        snap=self.s.snapshot()
        self.assertEqual(snap["people"][0]["display_posture"],"sitting")
        self.assertEqual(snap["records"][0]["posture"],"unknown")
        self.assertEqual(self.s.history(0,5)["records"][0]["posture"],"unknown")
        with patch("ai.state.now_ms",return_value=observed_at+701):
            self.assertEqual(self.s.snapshot()["people"][0]["display_posture"],"unknown")
    def test_unmeasurable_person_stays_visible_in_metadata(self):
        self.calib()
        self.publish([dict(ob(None,reason="ankles hidden"),posture="unknown",motion="unknown")])
        snap=self.s.snapshot()
        self.assertEqual(snap["records"],[])
        self.assertIsNone(snap["people"][0]["x_m"])

class AuditTests(unittest.TestCase):
    def test_audit_running_and_timestamps(self):
        fixture=test_system.HTTPTests("test_local_no_login")
        fixture.setUp()
        try:
            fixture.calib();fixture.publish([dict(ob(),posture="standing",motion="stationary")])
            report=audit(f"http://127.0.0.1:{fixture.backend.server_port}",.25,.05)
            self.assertGreater(report["requests_ok"],0)
            self.assertEqual(report["unique_running_frames"],1)
            self.assertEqual(report["timestamp_mismatches"],0)
            self.assertEqual(report["posture_samples"],{"standing":1})
        finally:
            fixture.tearDown()

if __name__=="__main__":
    unittest.main()
