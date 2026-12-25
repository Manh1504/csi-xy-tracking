import unittest
from ai.activity import Activity
from ai.height import shoulders


class HeightTests(unittest.TestCase):
    def setUp(self):
        self.activity = Activity()

    def frames(self, start, y, label="unknown", tid=1, x=100, width=40, count=5):
        hidden = label == "unknown"
        for i in range(count):
            ob = dict(track_id=tid, pose_label=label, reason="ankles hidden" if hidden else "",
                      position_source="ankles", xy=None if hidden else (1, 1),
                      foot=None if hidden else (100, 200),
                      shoulders=None if y is None else (x, y, width))
            self.activity.update([ob], start+i*100, None)
        return ob

    def test_same_and_changed_height(self):
        self.frames(0, 50, "standing")
        for ts, y, expected in [(500, 50, "standing"), (1000, 100, "sitting"),
                                (1500, 50, "standing")]:
            ob = self.frames(ts, y)
            self.assertEqual(ob["display_posture"], expected)
            self.assertEqual(ob["posture_display_source"], "height")
            self.assertEqual(ob["posture_display_observed_at_ms"], 400)
            self.assertEqual(ob["posture"], "unknown")
            self.assertIsNone(ob["xy"])

    def test_seated_first(self):
        self.frames(0, 100, "sitting")
        self.assertEqual(self.frames(500, 100)["display_posture"], "sitting")
        self.assertEqual(self.frames(1000, 50)["display_posture"], "standing")
        self.assertEqual(self.frames(1500, 100, "sitting")["posture_display_source"], "observed")

    def test_no_transfer_or_stale_reuse(self):
        self.frames(0, 50, "standing")
        self.assertEqual(self.frames(500, 50, tid=2)["display_posture"], "unknown")
        self.assertEqual(self.frames(1500, 50)["display_posture"], "unknown")

    def test_uncertain(self):
        self.frames(0, 50, "standing")
        self.frames(500, None)
        for ts, y, x, width in [(1000, 50, 200, 40), (1500, 50, 100, 60),
                                 (2000, 75, 100, 40), (2500, None, 100, 40)]:
            self.assertEqual(self.frames(ts, y, x=x, width=width)["display_posture"], "unknown")

    def test_no_feedback(self):
        self.frames(0, 50, "standing")
        self.assertEqual(self.frames(500, 50, count=310)["display_posture"], "unknown")

    def test_shoulders(self):
        pose = [[0,0,0]]*5 + [[80,50,.9], [120,50,.9]]
        self.assertEqual(shoulders(pose), (100,50,40))
        pose[6][2] = .1
        self.assertIsNone(shoulders(pose))

    def test_occluded_anchor_without_both_feet(self):
        for ts in range(0, 500, 100):
            ob = dict(track_id=1, pose_label="sitting", reason="ankles hidden",
                      position_source="ankles", xy=None, foot=None, shoulders=(100,100,40))
            self.activity.update([ob], ts, None)
        result = self.frames(500, 100, count=160)
        self.assertEqual(result["posture_display_source"], "height")
        self.assertEqual(result["display_posture"], "sitting")
        self.assertEqual(result["posture"], "unknown")
        self.assertIsNone(result["xy"])
        self.assertEqual(self.frames(16500, 50)["display_posture"], "unknown")

    def test_cold_start(self):
        self.assertEqual(self.frames(0, 100)["display_posture"], "unknown")

    def test_contradiction(self):
        self.frames(0, 100, "sitting")
        self.frames(500, 50, "standing", count=1)
        self.assertEqual(self.frames(600, 100)["display_posture"], "unknown")

    def test_labels_fit_crowded_region(self):
        from ai.worker import label_slot
        slots = []
        for anchor in [(20, 20), (28, 42), (35, 42), (310, 193)]:
            x,y,w,h = label_slot(anchor, (190,23), (320,200), slots)
            self.assertTrue(0 <= x <= 320-w and 34 <= y <= 200-h)
            for a,b,c,d in slots:
                self.assertTrue(x+w <= a or a+c <= x or y+h <= b or b+d <= y)
            slots.append((x,y,w,h))
