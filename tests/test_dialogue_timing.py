"""Source-frame identity across timing tables, nested revisions and real CFR picture export."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tools import cinema_finecut as cut
from tools import dialogue_timing as timing


def plan():
    clip = {"source": "take", "title": "对白", "crop": [0, 0, 64, 32]}
    return {
        "version": 1,
        "title": "演练",
        "before_label": "v0",
        "after_label": "v1",
        "reference": "v0.mp4",
        "fps": 24,
        "total_frames": 12,
        "anchors": [0, 6, 12],
        "canvas": [64, 32],
        "active_height": 32,
        "sources": {"take": dict(path="take.mp4", width=64, height=32, frames=249, matrix="bt709")},
        "shots": [
            dict(clip, id="A", group="A", start=0, end=6, src_in=2, skip=[1, 4]),
            dict(clip, id="B", group="B", start=6, end=12, src_in=242, skip=[1]),
        ],
    }


def table():
    return {
        "fps": 24,
        "segments": [
            dict(start=0, end=6, frames=3, mode="pause"),
            dict(start=6, end=12, frames=4, mode="speech"),
        ],
        "frames": [0, 0, 1, 2, 2, 2, 3, 4, 4, 5, 6, 6, 7],
    }


def revision(label, edits):
    return dict(
        version=2,
        after_label=label,
        edits=edits,
        parent="",
        parent_sha256="",
        reference="before.mp4",
        reference_sha256="",
        board_sha256="",
        notes=[],
        decisions="choices.json",
    )


def split(at, name):
    return dict(at=at, id=name, title="反应", crop=[16, 8, 32, 16])


def sources(result):
    return [timing.source_frames(row) for row in result["shots"]]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return cut.digest(path)


class TimingTests(unittest.TestCase):
    def test_reject_negative_subtitles_collapse_and_repeated_or_reversed_source(self):
        for a, b in [(-1, 2), (0, 1), (3, 2), (0, 4), (True, 2)]:
            with self.subTest(a=a, b=b), self.assertRaises(ValueError):
                timing.remap_cues([dict(start=a, end=b)], [0, 0, 1])
        for chosen in ([2, 2], [4, 3], [True], [-1]):
            with self.assertRaises(ValueError):
                timing.splice({"id": "A"}, chosen)

    def test_pacing_summary_and_stale_input(self):
        config = dict(
            fps=24,
            segments=[
                dict(start=2, end=12, frames=4, mode="pause"),
                dict(start=14, end=34, frames=18, mode="speech"),
            ],
        )
        clock, stats = timing.build(config, 48)
        self.assertEqual(stats["frames"], 40)
        self.assertEqual(stats["saved_frames"], {"speech": 2, "pause": 6})
        self.assertEqual(timing.build(clock, 48)[0], clock)
        with self.assertRaises(ValueError):
            timing.build(clock, 49)

    def test_half_open_map_and_inverse_do_not_repeat_dropped_frames(self):
        frames = timing.frame_map(12, table()["segments"])
        self.assertEqual(frames, table()["frames"])
        self.assertEqual(
            [timing.source_position(frames, i) for i in range(7)], [1, 2, 5, 6, 8, 9, 11]
        )
        for bad in (-1, 7):
            with self.assertRaises(ValueError):
                timing.source_position(frames, bad)
        self.assertEqual(timing.frame_map(4, []), list(range(5)))
        cue = dict(start=6, end=12, text="对白", speaker="乙")
        self.assertEqual(timing.remap_cues([cue], frames), [cue | {"start": 3, "end": 7}])

    def test_all_short_trims_preserve_handles_and_emit_each_record_frame_once(self):
        for length in range(1, 17):
            for keep in range(1, length + 1):
                f = timing.frame_map(
                    length + 5, [dict(start=2, end=2 + length, frames=keep, mode="speech")]
                )
                self.assertEqual(f[:3], [0, 1, 2])
                self.assertEqual(f[-4:], list(range(keep + 2, keep + 6)))
                selected = [i for i in range(len(f) - 1) if f[i + 1] > f[i]]
                self.assertEqual([f[i] for i in selected], list(range(keep + 5)))
                self.assertEqual([timing.source_position(f, i) for i in range(keep + 5)], selected)

    def test_invalid_intervals_and_tampered_table(self):
        first, last = table()["segments"]
        for change in (
            {"start": 5},
            {"start": True},
            {"end": 13},
            {"end": 6},
            {"frames": 0},
            {"frames": 7},
            {"frames": 1.0},
            {"mode": "stretch"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                timing.frame_map(12, [first, last | change])
        for i, value in ((0, 1), (1, True), (2, 0), (4, 4), (8, 2), (12, 6)):
            altered = table()
            altered["frames"][i] = value
            with self.subTest(i=i), self.assertRaises(ValueError):
                timing.retime(plan(), altered)
        with self.assertRaises(ValueError):
            timing.retime(plan(), table() | {"fps": 25})

    def test_retime_preserves_preexisting_omissions_and_anchor_boundaries(self):
        before = plan()
        self.assertEqual(sources(before), [[2, 4, 5, 7, 8, 9], [242, 244, 245, 246, 247, 248]])
        result = timing.retime(before, table())
        self.assertEqual(result["anchors"], [0, 3, 7])
        self.assertEqual(sources(result), [[4, 5, 9], [242, 245, 246, 248]])
        board = cut.compile_board(result)
        self.assertEqual(
            [(s["src_in"], s["src_out"], s["skip"]) for s in board["shots"]],
            [(4, 10, [2, 3, 4]), (242, 249, [1, 2, 5])],
        )
        self.assertEqual(before, plan())
        result["sources"]["take"]["frames"] = 248
        with self.assertRaises(ValueError):
            cut.compile_board(result)

    def test_omission_order_bounds_and_trim_removing_a_whole_shot(self):
        for skip in ([0, 0], [2, 1], [True], [-1], [7]):
            with self.subTest(skip=skip), self.assertRaises(ValueError):
                timing.source_frames(plan()["shots"][0] | {"skip": skip})
        segment = dict(start=0, end=12, frames=1, mode="pause")
        with self.assertRaises(ValueError):
            timing.retime(
                plan(), dict(fps=24, segments=[segment], frames=timing.frame_map(12, [segment]))
            )

    def test_slip_split_and_fades_on_original_source_coordinates(self):
        base = plan()
        base["shots"][0].update(fade_in=1, fade_out=1)
        snapshot = deepcopy(base)
        edits = {"A": {"slip": 1, "splits": [split(2, "A2"), split(4, "A3")]}}
        revised = cut.revise_plan(base, revision("v2", edits))
        self.assertEqual(base, snapshot)
        self.assertEqual(sources(revised)[:3], [[3, 5], [6, 8], [9, 10]])
        self.assertEqual(
            [
                (s["id"], s["group"], s.get("fade_in"), s.get("fade_out"))
                for s in revised["shots"][:3]
            ],
            [("A", "A", 1, None), ("A2", "A", None, None), ("A3", "A", None, 1)],
        )
        self.assertEqual(revised["shots"][1]["crop"], [16, 8, 32, 16])

    def test_split_uses_record_position_even_when_the_take_starts_much_later(self):
        base = plan()
        base["shots"][1].pop("skip")
        child = cut.revise_plan(
            base, revision("v2", {"B": {"slip": -2, "splits": [split(8, "B2")]}})
        )
        self.assertEqual(sources(child)[1:], [[240, 241], [242, 243, 244, 245]])
        self.assertEqual(child["anchors"], [0, 6, 12])

    def test_bad_revision_rejected(self):
        for edits in (
            {"unknown": {}},
            {"A": {"slip": True}},
            {"A": {"slip": -3}},
            {"B": {"slip": 1}},
            {"A": {"splits": [split(0, "head")]}},
            {"A": {"splits": [split(6, "tail")]}},
            {"A": {"splits": [split(4, "X"), split(2, "Y")]}},
            {"A": {"splits": [split(3, "B")]}},
            {"A": {"skip": [1]}},
            {"A": {"crop": [0, 0, 66, 32]}},
        ):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                cut.revise_plan(plan(), revision("v2", edits))


class RevisionChainTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.prod = Path(temp.name).resolve()
        self.v1, self.v2, self.v3 = [self.prod / f"experiments/v{i}/plan.json" for i in range(1, 4)]
        save(self.v1, plan())
        self.timing = self.v2.with_name("timing.json")
        self.add_revision(
            self.v1,
            self.v2,
            {"A": {"slip": 1}},
            timing=self.timing.name,
            timing_sha256=save(self.timing, table()),
        )
        self.add_revision(
            self.v2,
            self.v3,
            {
                "A": {"slip": -1, "splits": [split(1, "A2")]},
                "B": {"slip": -2, "splits": [split(5, "B2")]},
            },
        )

    def add_revision(self, parent, config, edits, **extra):
        base = cut.load_plan(parent)
        ref = self.prod / (base["after_label"] + ".mp4")
        ref.write_bytes(b"baseline media")
        data = revision(config.parent.name, edits)
        data.update(
            parent=str(parent.relative_to(self.prod)),
            parent_sha256=cut.digest(parent),
            reference=ref.name,
            reference_sha256=cut.digest(ref),
            board_sha256=save(ref.with_suffix(".board.json"), cut.compile_board(base)),
            **extra,
        )
        save(config, data)

    def test_nested_plan_slips_and_splits_after_retiming_without_reapplying_mapping(self):
        current = cut.load_plan(self.v3)
        self.assertEqual(
            (current["before_label"], current["after_label"], current["total_frames"]),
            ("v2", "v3", 7),
        )
        self.assertNotIn("frame_map", current)
        self.assertNotIn("segments", current)
        self.assertEqual(sources(current), [[4], [5, 9], [240, 243], [244, 246]])
        self.assertEqual(
            [row.get("skip") for row in current["shots"]], [None, [1, 2, 3], [1, 2], [1]]
        )
        self.assertEqual(cut.load_plan(self.v2)["frame_map"], table()["frames"])

    def test_nested_parent_timing_and_board_locks(self):
        for file in (
            self.v1,
            self.v2,
            self.timing,
            self.prod / "v1.board.json",
            self.prod / "v2.board.json",
        ):
            original = file.read_bytes()
            file.write_bytes(original + b" ")
            with self.subTest(path=file), self.assertRaises(ValueError):
                cut.load_plan(self.v3)
            file.write_bytes(original)

    def test_timing_replacement_with_fresh_digest_still_requires_a_consistent_map(self):
        updated = json.loads(self.v2.read_bytes())
        altered = table()
        altered["frames"][8] = 6
        updated["timing_sha256"] = save(self.timing, altered)
        save(self.v2, updated)
        with self.assertRaises(ValueError):
            cut.load_plan(self.v2)

    def test_parent_and_timing_paths_stay_inside_their_respective_roots(self):
        updated = json.loads(self.v2.read_bytes())
        for change in (
            {"parent": "../neighbor/experiments/v1/plan.json"},
            {"timing": "../v1/timing.json"},
        ):
            save(self.v2, updated | change)
            with self.subTest(change=change), self.assertRaises(PermissionError):
                cut.load_plan(self.v2)

    def test_rehashed_but_unrelated_board_cannot_be_used_as_parent(self):
        data = json.loads(self.v3.read_bytes())
        data["board_sha256"] = save(self.prod / "v2.board.json", cut.compile_board(plan()))
        save(self.v3, data)
        with self.assertRaises(ValueError):
            cut.load_plan(self.v3)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_real_cfr_source_color_identity_after_two_revisions(self):
        # Distinct Y, U, V markers expose repeated or shifted source frames on either side of the 10s seek.
        take = self.prod / "take.mp4"
        out = self.prod / "out.mp4"
        expected = [4, 5, 9, 240, 243, 244, 246]
        colors = {f: (40 + i * 25, 80 + i * 15, 180 - i * 15) for i, f in enumerate(expected)}
        raw = bytearray()
        for f in range(249):
            y, u, v = colors.get(f, (16, 128, 128))
            raw += bytes([y]) * 2048 + bytes([u]) * 512 + bytes([v]) * 512
        subprocess.run(
            [
                *cut.FF,
                "-f",
                "rawvideo",
                "-pix_fmt",
                "yuv420p",
                "-s",
                "64x32",
                "-framerate",
                "24",
                "-i",
                "-",
                "-c:v",
                "libx264",
                "-crf",
                "0",
                "-g",
                "249",
                "-sc_threshold",
                "0",
                str(take),
            ],
            input=raw,
            check=True,
        )
        result = cut.load_plan(self.v3)
        result["sources"]["take"]["sha256"] = cut.digest(take)
        cut.picture(self.prod, result, out)
        decoded = subprocess.check_output(
            [*cut.FF, "-i", str(out), "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]
        )
        self.assertEqual(len(decoded), len(expected) * 3072)
        for i, source in enumerate(expected):
            with self.subTest(frame=i, source=source):
                for offset, level in zip((1056, 2320, 2832), colors[source], strict=True):
                    self.assertAlmostEqual(decoded[i * 3072 + offset], level, delta=4)
        self.assertEqual(
            json.loads(out.with_suffix(".board.json").read_bytes()), cut.compile_board(result)
        )


if __name__ == "__main__":
    unittest.main()
