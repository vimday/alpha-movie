"""Offline fine-cut review, QC locks and timeline export."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import cinema_finecut as cut
from tools import dialogue_timing, finecut_review


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


class FinecutSession(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.prod = self.root / "productions/demo"
        self.config = self.prod / "experiments/revision/plan.json"
        self.before = self.prod / "exports/v1/旧版 #1.mp4"
        self.after = self.prod / "exports/v2/新版 & 2.mp4"
        for p in (self.config, self.before, self.after):
            p.parent.mkdir(parents=True)
        self.before.write_bytes(b"before")
        self.after.write_bytes(b"after")
        self.original = {
            "fps": 24,
            "total_frames": 12,
            "shots": [
                {"id": "A", "title": "抬头", "edit": {"start_frame": 0, "end_frame": 6}},
                {"id": "B", "title": "停步", "edit": {"start_frame": 6, "end_frame": 12}},
            ],
        }
        old_board = self.before.with_suffix(".board.json")
        write(old_board, self.original)
        clip = {"title": "镜头", "source": "take", "crop": [0, 0, 64, 32], "src_in": 0}
        self.plan = {
            "version": 1,
            "fps": 24,
            "total_frames": 12,
            "title": "路口",
            "before_label": "v1",
            "after_label": "v2",
            "canvas": [64, 32],
            "active_height": 32,
            "sources": {"take": {"width": 64, "height": 32, "frames": 12, "matrix": "bt709"}},
            "shots": [
                dict(clip, id="A1", group="A", start=0, end=3),
                dict(clip, id="A2", group="A", start=3, end=5),
                dict(clip, id="B1", group="B", start=5, end=12),
            ],
            "reference": str(self.before.relative_to(self.prod)),
            "reference_sha256": cut.digest(self.before),
            "board_sha256": cut.digest(old_board),
            "notes": ["a.json", "b.json"],
            "decisions": "decisions.json",
        }
        self.notes = [
            dict(id=sid, focus_frame=f, **dict.fromkeys(cut.AXES, "观察"))
            for sid, f in (("A", 5), ("B", 8))
        ]
        self.choices = {
            "A": {"focus_frame": 4, "changes": ["反应镜"], "decision": "插入近景。"},
            "B": {"changes": ["剪辑"], "decision": "提前一帧。"},
        }
        write(self.config, self.plan)
        for name, note in zip(self.plan["notes"], self.notes, strict=True):
            write(self.config.parent / name, [note])
        write(self.config.parent / "decisions.json", self.choices)
        self.board = self.after.with_suffix(".board.json")
        self.sidecar = self.after.with_suffix(".finecut.json")
        self.html = self.after.with_suffix(".finecut.html")
        self.qc = self.after.with_suffix(".qc.json")
        write(self.board, cut.compile_board(self.plan))
        self.record = dict(
            status="PASS",
            issues=[],
            movie_sha256=cut.digest(self.after),
            board_sha256=cut.digest(self.board),
            plan_sha256=cut.digest(self.config),
        )
        write(self.qc, self.record)
        # Skip only the external media probe. Exercise real report assembly and HTML export.
        self.enterContext(patch.object(finecut_review, "verify_movie"))

    def test_split_and_retimed_groups_keep_original_focus_and_titles(self):
        report = cut.assemble_report(self.plan, self.original, self.notes, self.choices)
        self.assertEqual((report["changed_groups"], report["picture_cuts"]), (2, 3))
        a, b = report["shots"]
        self.assertEqual(
            (a["title"], a["clip_ids"], a["reference_focus"], a["focus_frame"]),
            ("抬头", ["A1", "A2"], 5, 4),
        )
        self.assertEqual((b["reference_start"], b["start_frame"], b["focus_frame"]), (6, 5, 8))

    def test_order_coverage_focus_and_required_observations(self):
        a, b = self.notes
        for notes in ([a], [b, a], [a, b | {"sound": " "}], [a | {"focus_frame": 6}, b]):
            with self.subTest(notes=notes), self.assertRaises(ValueError):
                cut.assemble_report(self.plan, self.original, notes, self.choices)
        for delta in (
            {"focus_frame": 5},
            {"focus_frame": True},
            {"decision": ""},
            {"changes": []},
            {"changes": [""]},
        ):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                cut.assemble_report(
                    self.plan,
                    self.original,
                    self.notes,
                    self.choices | {"A": self.choices["A"] | delta},
                )
        self.plan["shots"][1]["group"] = "B"
        self.plan["shots"][2]["group"] = "A"
        with self.assertRaises(ValueError):
            cut.assemble_report(self.plan, self.original, self.notes, self.choices)

    def test_failed_stale_and_incomplete_qc_preserve_both_previous_exports(self):
        self.assertEqual(cut.export_review(self.config, self.after), self.html)
        prior = (self.html.read_bytes(), self.sidecar.read_bytes())
        invalid = [self.record | {"status": "FAIL"}, self.record | {"issues": ["missing frame"]}]
        for key in ("movie_sha256", "board_sha256", "plan_sha256"):
            invalid.append(self.record | {key: "stale"})
            invalid.append({k: v for k, v in self.record.items() if k != key})
        for record in invalid:
            write(self.qc, record)
            with self.subTest(record=record), self.assertRaises(ValueError):
                cut.export_review(self.config, self.after)
            self.assertEqual((self.html.read_bytes(), self.sidecar.read_bytes()), prior)

    def test_unrelated_timeline_or_modified_reference_stops_before_export(self):
        for path in (self.board, self.before, self.before.with_suffix(".board.json")):
            contents = path.read_bytes()
            write(path, {})
            with self.subTest(path=path), self.assertRaises(ValueError):
                cut.export_review(self.config, self.after)
            self.assertFalse(self.sidecar.exists())
            self.assertFalse(self.html.exists())
            path.write_bytes(contents)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_cli_retime_picture_and_export_review_from_mixed_movie(self):
        # Use the script entry point in a fresh process with real ffprobe checks.
        subprocess.run(
            [
                *cut.FF,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=64x32:r=24:d=0.5",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=48000:cl=stereo:d=0.5",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(self.before),
            ],
            check=True,
        )
        key = self.before.relative_to(self.prod).as_posix()
        self.plan["sources"]["take"].update(path=key, sha256=cut.digest(self.before))
        write(self.config, self.plan)
        old_board = self.before.with_suffix(".board.json")
        write(old_board, cut.compile_board(self.plan))
        revision = self.prod / "experiments/trim/plan.json"
        revision.parent.mkdir()
        clock, _ = dialogue_timing.build(
            dict(fps=24, segments=[dict(start=5, end=12, frames=4, mode="speech")]), 12
        )
        timing = revision.with_name("timing.json")
        write(timing, clock)
        write(
            revision,
            dict(
                version=2,
                after_label="v3",
                parent=self.config.relative_to(self.prod).as_posix(),
                parent_sha256=cut.digest(self.config),
                reference=key,
                reference_sha256=cut.digest(self.before),
                board_sha256=cut.digest(old_board),
                timing=timing.name,
                timing_sha256=cut.digest(timing),
                notes=["notes.json"],
                decisions="choices.json",
                edits={},
            ),
        )
        notes = [
            dict(id=sid, focus_frame=f, **dict.fromkeys(cut.AXES, "观察"))
            for sid, f in [("A1", 1), ("A2", 4), ("B1", 9)]
        ]
        choices = {
            row["id"]: dict(changes=["节奏"] if row["id"] == "B1" else [], decision="复听")
            for row in notes
        }
        write(revision.with_name("notes.json"), notes)
        write(revision.with_name("choices.json"), choices)

        command = [sys.executable, cut.__file__, str(revision)]
        picture = self.after.with_name("picture.mp4")
        summary = json.loads(subprocess.check_output([*command, "--picture", str(picture)]))
        self.assertEqual((summary["frames"], summary["picture_cuts"]), (9, 3))
        subprocess.run(
            [
                *cut.FF,
                "-y",
                "-i",
                str(picture),
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=48000:cl=stereo:d=0.375",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                str(self.after),
            ],
            check=True,
        )
        shutil.copyfile(picture.with_suffix(".board.json"), self.board)
        self.qc.unlink()
        result = json.loads(subprocess.check_output([*command, "--review", str(self.after)]))
        self.assertEqual(Path(result["review"]), self.html)
        data = json.loads(self.sidecar.read_bytes())
        self.assertEqual((data["reference_frames"], data["total_frames"]), (12, 9))
        self.assertEqual(data["frame_map"], clock["frames"])
        self.assertEqual(data["after_sha256"], cut.digest(self.after))
        body = self.html.read_text(encoding="utf-8")
        self.assertNotIn(str(self.prod), body)
        meta = json.loads(re.search(r'id="meta">(.*?)</script>', body, re.S)[1])
        self.assertEqual(meta["frame_map"], clock["frames"])
        otio = json.loads(self.after.with_suffix(".otio").read_bytes())
        picture, mix = otio["tracks"]["children"]
        self.assertEqual(
            [c["markers"][0]["marked_range"]["start_time"]["value"] for c in picture["children"]],
            [1, 4, clock["frames"][9]],
        )
        self.assertEqual(picture["children"][-1]["metadata"]["alpha_movie"]["skip"], [1, 3, 5])
        self.assertEqual(mix["children"][0]["source_range"]["duration"]["value"], 9)
        edl = self.after.with_suffix(".edl").read_text(encoding="utf-8")
        self.assertEqual(edl.count("* FROM CLIP NAME: " + self.after.name), 3)
        self.assertIn("00:00:00:05 00:00:00:09 01:00:00:05 01:00:00:09", edl)
