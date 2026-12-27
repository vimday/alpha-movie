"""The re-edit uses master time, preserving the original take as metadata only."""

import json
import tempfile
import unittest
from pathlib import Path

from tools.finecut_nle import export


class FinecutNLETests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.movie = Path(root.name) / "剪辑 #1.mp4"
        self.movie.write_bytes(b"master")
        self.board = {"title": "成片", "fps": 24, "total_frames": 72, "shots": []}
        for sid, group, a, b in [("A", "A", 0, 24), ("A-R", "A", 24, 48), ("B", "B", 48, 72)]:
            self.board["shots"].append(
                dict(
                    id=sid,
                    title="画面",
                    group=group,
                    source_key="endcard" if sid == "B" else "take",
                    src_in=7,
                    crop=[20, 40, 1800, 820],
                    edit=dict(start_frame=a, end_frame=b),
                )
            )
        self.movie.with_suffix(".board.json").write_text(json.dumps(self.board))
        self.report = {
            "fps": 24,
            "total_frames": 72,
            "shots": [
                dict(
                    id="A",
                    start_frame=0,
                    end_frame=48,
                    focus_frame=24,
                    decision="切反应镜",
                    clip_ids=["A", "A-R"],
                ),
                dict(id="B", start_frame=48, end_frame=72, focus_frame=71, decision="尾卡留足"),
            ],
        }

    def test_editable_picture_decisions_and_unbroken_master_audio(self):
        otio, edl = export(self.movie, self.report)
        self.assertEqual(
            (otio, edl), (self.movie.with_suffix(".otio"), self.movie.with_suffix(".edl"))
        )
        doc = json.loads(otio.read_bytes())
        picture, audio = doc["tracks"]["children"]
        self.assertEqual((picture["kind"], audio["kind"]), ("Video", "Audio"))
        clips, mix = picture["children"], audio["children"]
        self.assertEqual(len(mix), 1)
        self.assertEqual(mix[0]["source_range"]["start_time"]["value"], 0)
        self.assertEqual(mix[0]["source_range"]["duration"]["value"], 72)
        self.assertEqual([c["source_range"]["start_time"]["value"] for c in clips], [0, 24, 48])
        for clip in clips + mix:
            ref = clip["media_references"][clip["active_media_reference_key"]]
            self.assertEqual(ref["target_url"], self.movie.resolve().as_uri())
            self.assertEqual(ref["available_range"]["duration"]["value"], 72)
        self.assertEqual([len(c["markers"]) for c in clips], [0, 1, 1])
        markers = [c["markers"][0] for c in clips[1:]]
        self.assertEqual([m["comment"] for m in markers], ["切反应镜", "尾卡留足"])
        self.assertEqual([m["marked_range"]["start_time"]["value"] for m in markers], [24, 71])
        meta = clips[-1]["metadata"]["alpha_movie"]
        self.assertEqual(
            (meta["source_key"], meta["src_in"], meta["crop"]), ("endcard", 7, [20, 40, 1800, 820])
        )
        events = edl.read_text(encoding="utf-8")
        self.assertEqual(events.count("* FROM CLIP NAME: " + self.movie.name), 3)
        self.assertIn("00:00:01:00 00:00:02:00 01:00:01:00 01:00:02:00", events)

    def test_reject_stale_or_misplaced_notes_without_overwriting(self):
        otio, edl = export(self.movie, self.report)
        old = otio.read_bytes(), edl.read_bytes()
        for change in [
            dict(focus_frame=48),
            dict(clip_ids=["A"]),
            dict(start_frame=1),
            dict(id="stale"),
        ]:
            report = dict(
                self.report, shots=[self.report["shots"][0] | change, self.report["shots"][1]]
            )
            with self.subTest(change=change), self.assertRaises(ValueError):
                export(self.movie, report)
        self.assertEqual((otio.read_bytes(), edl.read_bytes()), old)
