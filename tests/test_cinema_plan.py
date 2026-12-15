"""Exercise the public example without a provider, credentials or real media."""

import json
import shlex
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.cinema_inserts import conform
from tools.cinema_plan import plan, round_budget, selected_stills
from tools.cinema_rehearsal import rehearsal, timestamp, verify_panels
from tools.sb2gflow import build, camera_units

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/elevator/storyboard.json"
SIMPLE = ROOT / "templates/storyboard.template.json"


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.board = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.shots = {shot["id"]: shot for shot in self.board["shots"]}
        self.script = (EXAMPLE.parent / self.board["source"]).read_text(encoding="utf-8")

    def test_shared_take_is_charged_once_and_local_work_is_separate(self):
        report = plan(self.board)
        self.assertEqual((report["takes"], report["estimated_credits"]), (3, 42))
        self.assertEqual(plan(self.board, ["S03"]), plan(self.board, ["S02", "S03"]))
        panel, pair, reaction, reuse, local = report["units"]
        self.assertEqual(pair["shots"], ["S02", "S03"])
        self.assertIn("快递员同期说", pair["motion"])
        self.assertIn("17", panel["post"][0])
        self.assertNotIn("17", panel["motion"])
        self.assertEqual(reaction["independent_audio"], [["收件人", "我在你后面。", [156, 198]]])
        self.assertNotIn("我在你后面", reaction["motion"])
        self.assertEqual(reuse["frames"], [48, 96])
        self.assertNotIn("motion", local)
        self.assertEqual(plan(self.board, ["S05", "S06"])["takes"], 0)

    def test_subtitles_can_cross_a_cut_but_cannot_overlap_each_other(self):
        srt = rehearsal(self.board, self.script)
        self.assertIn("00:00:04,167 --> 00:00:06,167\n快递员　这回你自己来拿。", srt)
        self.assertEqual(timestamp(24 * 3600, 24), "01:00:00,000")
        with self.assertRaisesRegex(ValueError, "S04"):
            rehearsal(self.board, self.script.replace("后面", "左边"))
        self.shots["S04"]["voice"][0] = 147
        with self.assertRaisesRegex(ValueError, "S04"):
            rehearsal(self.board, self.script)

    def test_silent_film_still_validates_the_entire_timeline(self):
        for shot in self.board["shots"]:
            shot.update(speaker="", zh_sub="", video_prompt=shot["action"])
            shot.pop("voice", None)
            shot.pop("record", None)
        self.assertEqual(rehearsal(self.board, "只听见电梯门开启。"), "")
        with self.assertRaisesRegex(ValueError, "Missing"):
            rehearsal(self.board, self.script)

    def test_picture_gap_and_outdated_direction(self):
        self.shots["S02"]["edit"]["start_frame"] += 1
        with self.assertRaisesRegex(ValueError, "S02"):
            rehearsal(self.board, self.script)
        self.shots["S02"]["edit"]["start_frame"] -= 1
        self.shots["S02"]["video_prompt"] = "旧稿"
        with self.assertRaisesRegex(ValueError, "S02"):
            plan(self.board)

    def test_an_eye_line_or_costume_change_is_checked_outside_selection(self):
        for key, field, wrong in (("S05", "setup", "door"), ("S04", "looks", [])):
            item = self.shots[key]["production"]
            original, item[field] = item[field], wrong
            with self.assertRaisesRegex(ValueError, key):
                plan(self.board, ["S01"])
            item[field] = original
        self.board["clocks"] = {
            "minutes": {"S01": 12, "S05": 14},
            "differences": [["S01", "S05", 1]],
        }
        with self.assertRaisesRegex(ValueError, "S05"):
            plan(self.board)

    def test_unknown_shots_and_too_short_camera_take(self):
        with self.assertRaisesRegex(ValueError, "S99"):
            plan(self.board, ["S99"])
        self.shots["S03"]["gen_duration_s"] = 4
        with self.assertRaisesRegex(ValueError, "door-open"):
            plan(self.board)
        # Four seconds cover the picture but cut off the last four frames of speech.
        self.shots["S02"]["gen_duration_s"] = 4
        with self.assertRaisesRegex(ValueError, "too short"):
            plan(self.board)

    def test_round_budget_no_implicit_authorization(self):
        self.assertTrue(round_budget(0, 0, 1)["needs_confirmation"])
        self.assertFalse(round_budget(10, 4, 5, 20)["needs_confirmation"])
        self.assertTrue(round_budget(10, 5, 5, 20)["needs_confirmation"])
        self.assertFalse(round_budget(10, 5, 0)["needs_confirmation"])
        for args in ((-1, 0, 1), (1, -1, 1), (1, 0, 0.5), (0, 0, 5, 0)):
            with self.assertRaises(ValueError):
                round_budget(*args)

    def test_checked_contact_sheets_use_only_temporary_bytes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            digest = sha256(b"demo").hexdigest()
            for name in ("cast.jpg", "panel.jpg"):
                (root / name).write_bytes(b"demo")
            meta = {
                "cast_sheet_sha256": digest,
                "cast_lock": {"快递员": {"path": "cast.jpg", "sha256": digest}},
                "layout": [{"name": "panel", "sha256": digest, "quadrants": list(self.shots)[:4]}],
            }
            (root / "panels.json").write_text(json.dumps(meta))
            self.board["cast_reference"] = {"快递员": "cast.jpg"}
            self.assertEqual(verify_panels(root, root, self.board)["S03"], ("panel", 2))
            manifest = {
                "sheets": [{"file": "panel.jpg", "sha256": digest, "crops": {"S03": [0, 0, 9, 9]}}]
            }
            (root / "stills.json").write_text(json.dumps(manifest))
            self.board["production"]["stills"] = "stills.json"
            self.assertIn("S03", selected_stills(root, self.board))
            (root / "panel.jpg").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                verify_panels(root, root, self.board)
            with self.assertRaisesRegex(ValueError, "Changed"):
                selected_stills(root, self.board)

    def test_replacement_keeps_duration_and_must_fit_source(self):
        insert = {
            "id": "detail",
            "title": "指尖",
            "source": "close",
            "first": 3,
            "top": 0,
            "end": 216,
        }
        edit = {
            "title": "alternate",
            "fps": 24,
            "sources": {"close": {"frames": 75}},
            "replace": [{"shots": ["S04"], "cut": [insert]}],
        }
        board, layers = conform(self.board, edit)
        self.assertEqual(board["total_frames"], 288)
        self.assertEqual(layers[0]["start"], 144)
        insert["first"] = 4
        with self.assertRaisesRegex(ValueError, "insufficient"):
            conform(self.board, edit)


class CommandTests(unittest.TestCase):
    def preview(self, path, *args, ok=True):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/sb2gflow.py"), str(path), *args],
            capture_output=True,
            check=False,
            text=True,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
        return result.stdout

    def test_only_paid_units_are_printed(self):
        output = self.preview(EXAMPLE, "--stage", "final")
        lines = [shlex.split(s) for s in output.splitlines() if s.startswith("gflow ")]
        self.assertEqual(
            [line[line.index("--max-credits") + 1] for line in lines], ["12", "18", "12"]
        )
        self.assertNotIn("我在你后面", output)
        self.assertNotIn("楼层数字", output)
        self.assertIn("generation credits: 42", output)
        preview = self.preview(EXAMPLE, "--stage", "previs", "--shots", "S03")
        self.assertIn("door-open", preview)
        self.assertIn("generation credits: 6", preview)
        self.preview(EXAMPLE, "--stage", "final", "--shots", "S03,bad", ok=False)

    def test_simple_template_and_invalid_selection(self):
        preview = self.preview(SIMPLE, "--stage", "previs")
        self.assertIn("--max-credits 4", preview)
        self.assertIn("无字幕", preview)
        self.assertNotIn("S02", preview)
        self.preview(SIMPLE, "--stage", "final", "--shots", "S01,no-such-id", ok=False)

    def test_first_frame_is_bound_to_the_unit_and_cannot_silently_fall_back(self):
        board = json.loads(EXAMPLE.read_text())
        board["production"]["first_frames"] = {"door-open": "opening frame.png"}
        (shot,) = camera_units(EXAMPLE, board, ["S03"])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "opening frame"):
                build(shot, board, "previs", None, root)
            (root / "opening frame.png").touch()
            cmd = shlex.split(build(shot, board, "previs", None, root)[0])
            self.assertEqual(cmd[2:5], ["i2v", "--initial-frame", "opening frame.png"])
        board["production"]["first_frames"] = {"S03": "wrong-unit.png"}
        with self.assertRaisesRegex(ValueError, "S03"):
            list(camera_units(EXAMPLE, board, ["S03"]))

    def test_reference_and_prompt_are_single_arguments(self):
        board = json.loads(SIMPLE.read_text())
        shot = board["shots"][0]
        board["characters"] = {"actor": "actor ref.png"}
        shot.update(mode="r2v", refs=["actor"], prompt="It's quiet. $HOME")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "actor ref.png").touch()
            cmd = shlex.split(build(shot, board, "final", None, root)[0])
            self.assertEqual(cmd[cmd.index("--ref") + 1], "actor ref.png")
            self.assertEqual(cmd[-1], shot["prompt"])
