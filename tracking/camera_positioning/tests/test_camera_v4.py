import threading
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3
import numpy as np

from ai.activity import Activity
from ai.geometry import Geometry
from ai.worker import ankle_hint
from ai.state import State


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s=State(Path(tmp.name)/'results',Path(tmp.name)/'calibration.json')
        self.epoch=self.s.new_source()
        self.s.raw_frame(np.zeros((100,100,3),dtype=np.uint8),self.epoch)
        self.calib()
        self.s.start_recorder()
        self.addCleanup(self.finish)

    def calib(self):
        self.s.calibrate(dict(run_id=self.s.run_id,source_epoch=self.epoch,image_size=[100,100],
                              points=[[15,10],[85,10],[95,90],[5,90]],width_m=4,depth_m=4))

    def finish(self):
        if self.s.recorder.thread.is_alive():
            self.s.recorder.close()

    def send(self, i):
        s=self.s
        s.raw_frame(np.zeros((100,100,3),dtype=np.uint8),self.epoch)
        raw,geom=s.next_frame(-1)
        return s.publish(None,raw,geom,[dict(track_id=i,xy=(1.,1.)),
            dict(track_id=99,xy=(2.,2.),position_source="prediction")],b'jpg','running')

    def test_stalled_writer_live_and_flush(self):
        s=self.s
        gate=threading.Event()
        started=threading.Event()
        write=s.recorder.write
        def slow(db,rows):
            started.set()
            gate.wait(3)
            write(db,rows)
        s.recorder.write=slow
        try:
            self.send(1)
            self.assertTrue(started.wait(1))
            for i in range(2,42):
                self.assertTrue(self.send(i))
            self.assertEqual(s.view(-1,0)['records'][0]['sample_id'],41)
            self.assertEqual(s.snapshot()['recorded_rows'],0)
            self.assertEqual(s.diagnostics()['pending_rows'],41)
            self.assertEqual(s.history(0,100)['records'],[])
            self.assertFalse(gate.is_set())
        finally:
            gate.set()
        s.recorder.close()
        rows=s.history(0,100)['records']
        self.assertEqual([(r['track_id'],r['sample_id']) for r in rows],[(i,i) for i in range(1,42)])
        self.assertEqual(s.snapshot()['recorded_rows'],41)
        self.assertEqual(s.diagnostics()['pending_rows'],0)

    def test_backpressure_releases_capture_and_revalidates(self):
        s=self.s
        s.recorder.capacity=1
        gate=threading.Event()
        write=s.recorder.write
        s.recorder.write=lambda db,rows:(gate.wait(2),write(db,rows))
        self.send(1)
        result=[]
        t=threading.Thread(target=lambda:result.append(self.send(2)))
        t.start()
        try:
            with s.cv:
                self.assertTrue(s.cv.wait_for(lambda:s.recorder.waits>0,1))
            s.lost()
        finally:
            gate.set()
            t.join(2)
        self.assertEqual(result,[False])
        s.recorder.close()
        self.assertEqual(len(s.history(0,5)['records']),1)

    def test_full_disk_visible(self):
        s=self.s
        with patch('builtins.print'), patch.object(s.recorder,'write',side_effect=sqlite3.OperationalError('test disk full')):
            self.send(1)
            s.recorder.thread.join(2)
        self.assertEqual(s.snapshot()['status'],'storage_error')
        self.assertEqual(s.snapshot()['recorded_rows'],0)
        self.assertEqual(s.diagnostics()['pending_rows'],1)
        with self.assertRaises(RuntimeError):
            s.recorder.close()

    def test_calibration_change_order(self):
        self.send(1)
        first=self.s.geom.id
        self.calib()
        self.send(2)
        self.s.recorder.close()
        self.assertEqual([r['calibration_id'] for r in self.s.history(0,10)['records']],[first,self.s.geom.id])


class MotionTests(unittest.TestCase):
    def setUp(self):
        self.g=SimpleNamespace(width=4,depth=4)
        self.a=Activity()

    def step(self,ts,x,**kw):
        o=dict(track_id=1,position_source='ankles',pose_label='standing' if x else 'unknown',
               reason='' if x else 'ankles hidden',xy=(x,1) if x else None,**kw)
        return o,self.a.update([o],ts,self.g)

    def test_one_spike(self):
        for i in range(11):
            self.step(i*50,1.)
        o,_=self.step(550,1.28)
        self.assertEqual(o['motion'],'stationary')
        self.assertEqual(o['xy'],(1.28,1))

    def test_id_jump(self):
        for i in range(6):
            self.step(i*100,1.)
        o,_=self.step(600,3.)
        self.assertEqual((o['motion'],o['display_posture']),('unknown','unknown'))

    def test_occlusion(self):
        for i in range(6):
            self.step(i*100,1+i*.1)
        ob,p=self.step(700,None,ankle_hint=(1.8,1))
        self.assertIsNone(ob['xy'])
        self.assertAlmostEqual(p[0]['x_m'],1.73)
        self.assertEqual(p[0]['position_source'],'prediction')
        self.assertEqual(self.step(800,None,posture_hint='possibly_sitting')[1],[])
        self.assertEqual(self.a.update([],850,self.g),[])

    def test_no_refresh(self):
        self.step(100,1.)
        self.assertEqual(self.step(800,None,ankle_hint=(1,1))[1],[])

    def test_hint_gate(self):
        g=Geometry([100,100],[[0,0],[90,0],[90,90],[0,90]],4,4,'test')
        box=(0,0,90,90)
        self.assertIsNotNone(ankle_hint([[30,70,.8],[50,70,.2]],box,g))
        self.assertIsNone(ankle_hint([[30,70,.8],[50,70,.9]],box,g))
        self.assertIsNone(ankle_hint([[30,5,.8],[50,70,.2]],box,g))
