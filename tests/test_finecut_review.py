"""Offline A/B review export, zero-based timeline, media and playback regression tests."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch
from urllib.parse import unquote

from tools import finecut_review


def report():
    common = {
        "title": "拍照",
        "story": "两个人靠拢。",
        "acting": "他抬头。",
        "cut": "切正面。",
        "sound": "听见快门。",
        "rhythm": "留停顿。",
        "decision": "让他转正。</script><script>oops()</script>",
        "private_path": "not-for-export",
    }
    return {
        "title": "对比 <测试>",
        "before_label": "昨日版",
        "after_label": "今日版",
        "fps": 24,
        "total_frames": 96,
        "private": "not-for-export",
        "shots": [
            dict(common, id="A", start_frame=0, end_frame=32, focus_frame=0, changes=[]),
            dict(common, id="B", start_frame=32, end_frame=48, focus_frame=47, changes=["声音", "剪辑"]),
            dict(common, id="C", start_frame=48, end_frame=96, focus_frame=95, changes=["剪辑"]),
        ],
    }


class FinecutReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.before = self.root / "昨日 #版" / "旧片 #1%.mp4"
        self.after = self.root / "today" / "新片 ? &.mp4"
        self.out = self.after.with_name("review.html")
        for movie in (self.before, self.after):
            movie.parent.mkdir()
            movie.write_bytes(b"VIDEOISNOTEMBEDDED" * 1024)

    def export(self):
        with patch.object(finecut_review, "verify_movie") as verify:
            path = finecut_review.build(self.before, self.after, report(), self.out)
        self.assertEqual(path, self.out)
        self.assertEqual(verify.call_args_list, [call(self.before, 24, 96), call(self.after, 24, 96)])
        return path.read_text(encoding="utf-8")

    def test_portable_urls_escaped_text_and_no_media_payload(self):
        page = self.export()
        self.assertNotIn(str(self.root), page)
        self.assertNotIn("not-for-export", page)
        self.assertNotIn("VIDEOISNOTEMBEDDED", page)
        self.assertNotIn("data:video", page)
        self.assertNotIn("</script><script>oops()", page)
        self.assertIn("default-src 'none'", page)
        data = json.loads(re.search(r'id="meta">(.*?)</script>', page, re.DOTALL)[1])
        self.assertEqual(data["title"], report()["title"])
        self.assertEqual(data["before_label"], report()["before_label"])
        self.assertEqual(data["shots"][1]["decision"], report()["shots"][1]["decision"])
        self.assertEqual(data["shots"][0]["changes"], [])
        for key, movie in [("before", self.before), ("after", self.after)]:
            url = data[key]
            self.assertNotRegex(url, r"[:#? &]")
            self.assertTrue(url.isascii())
            self.assertEqual((self.out.parent / unquote(url)).resolve(), movie.resolve())

    def test_local_page_preserves_escaped_filenames(self):
        before = "../old/%E6%97%A7.mp4"
        after = "new%20clip.mp4"
        html = finecut_review.page(report(), before, after)
        data = json.loads(re.search(r'id="meta">(.*?)</script>', html, re.DOTALL)[1])
        self.assertEqual((data["before"], data["after"]), (before, after))
        self.assertNotIn("</script><script>oops()", html)
        for bad_url in ("https://example.org", "//example.org", "///example.org", r"/\example.org", "data:video/mp4,"):
            with self.subTest(url=bad_url), self.assertRaises(ValueError):
                finecut_review.page(report(), before, bad_url)

    def test_rejects_bad_report_before_writing_or_reading_media(self):
        self.out.write_text("previous")
        invalid = [
            {"start_frame": 31},
            {"start_frame": 33},
            {"end_frame": 32},
            {"id": "A"},
            {"changes": "声音"},
            {"changes": [" "]},
            {"focus_frame": 31},
            {"focus_frame": 48},
            {"focus_frame": 32.0},
            {"focus_frame": True},
            {"acting": None},
            {"decision": ""},
        ]
        with patch.object(finecut_review, "verify_movie") as verify:
            for change in invalid:
                data = report()
                data["shots"][1].update(change)
                with self.subTest(change=change), self.assertRaises(ValueError):
                    finecut_review.build(self.before, self.after, data, self.out)
            for change in [{"total_frames": 97}, {"fps": True}, {"shots": []}, {"before_label": ""}]:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    finecut_review.build(self.before, self.after, report() | change, self.out)
            verify.assert_not_called()
        self.assertEqual(self.out.read_text(), "previous")

    def test_refuses_links_and_unrelated_folders(self):
        self.out.symlink_to(self.before)
        with self.assertRaisesRegex(ValueError, "覆盖"):
            finecut_review.build(self.before, self.after, report(), self.out)
        self.out.unlink()
        self.out.hardlink_to(self.before)
        with self.assertRaisesRegex(ValueError, "覆盖"):
            finecut_review.build(self.before, self.after, report(), self.out)
        with self.assertRaisesRegex(ValueError, "目录"):
            finecut_review.build(self.before, self.after, report(), self.root / "elsewhere/subdir/review.html")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_real_movie_mismatch_preserves_last_export(self):
        def make_clip(movie, frames):
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=blue:s=160x90:r=24",
                    "-frames:v",
                    str(frames),
                    "-c:v",
                    "libx264",
                    str(movie),
                ],
                check=True,
            )

        make_clip(self.before, 96)
        shutil.copyfile(self.before, self.after)
        finecut_review.build(self.before, self.after, report(), self.out)
        page = self.out.read_bytes()
        make_clip(self.after, 95)
        with self.assertRaisesRegex(ValueError, "帧数"):
            finecut_review.build(self.before, self.after, report(), self.out)
        self.assertEqual(self.out.read_bytes(), page)

    def _run_player(self, page, checks):
        meta = re.search(r'id="meta">(.*?)</script>', page, re.DOTALL)[1]
        script = re.search(r"<script>(.*?)</script>", page, re.DOTALL)[1]
        # A deterministic media clock exercises the exported controls without a browser service.
        setup = (
            """
        const assert = require('node:assert/strict');
        class Element {
          children = []; style = {}; classList = {toggle(){}};
          value = ''; paused = true; currentTime = 0; selectedIndex = 0;
          setAttribute(key,value) { this[key] = value; }
          append(child) { this.children.push(child); }
          add(child) { this.append(child); }
          remove(index) { this.children.splice(index,1); }
          replaceChildren() { this.children.length = 0; }
          play() { this.paused = false; this.onplay(); return Promise.resolve(); }
          pause() { this.paused = true; this.onpause(); }
        }
        const location = {hash:'#shot=B'}, window = {addEventListener(name,fn) {this[name]=fn;}};
        const elements = {}, Option = class {}, document = {
          getElementById(id) { return elements[id] ||= new Element(); },
          createElement() { return new Element(); }, addEventListener(){}
        };
        function cancelAnimationFrame() {}
        function requestAnimationFrame() {}
        document.getElementById('handles').value='1';
        document.getElementById('mode').value='shot';
        document.getElementById('a').muted=true;
        document.getElementById('b').muted=false;
        document.getElementById('meta').textContent = """
            + json.dumps(meta)
            + ";"
        )
        subprocess.run(["node", "-"], input=setup + script + checks, text=True, check=True)

    def test_retimed_export_probes_versions_independently_and_checks_mapping(self):
        data = report() | {"reference_frames": 192, "frame_map": [n // 2 for n in range(193)]}
        with patch.object(finecut_review, "verify_movie") as verify:
            finecut_review.build(self.before, self.after, data, self.out)
        self.assertEqual(verify.call_args_list, [call(self.before, 24, 192), call(self.after, 24, 96)])
        for bad in [
            None,
            list(range(97)),
            [0] * 192 + [96],
            [0, 1, 0] + data["frame_map"][3:],
            [False] + data["frame_map"][1:],
        ]:
            with self.assertRaisesRegex(ValueError, "frame_map"):
                finecut_review.page(data | {"frame_map": bad}, "a.mp4", "b.mp4")

    @unittest.skipUnless(shutil.which("node"), "optional JS playback checks")
    def test_native_clocks_duplicate_mapping_and_relisten(self):
        data = report() | {
            "reference_frames": 192,
            "frame_map": [n // 2 for n in range(193)],
            "segments": [{"start": 0, "end": 192, "frames": 96, "mode": "speech"}],
        }
        page = finecut_review.page(data, "a.mp4", "b.mp4")
        self._run_player(
            page,
            """
        assert.equal(current,47);
        $('versionA').onclick();
        assert.equal(current,95); // A94 and A95 map to B47. Only A95 was kept.
        assert.equal(total,192);
        $('prevFrame').onclick();
        assert.equal(current,94);
        $('versionB').onclick();
        assert.equal(current,47);
        $('audio').onclick();
        $('listen').onclick();
        assert.equal(current,32);
        assert.equal(end,48);
        assert.equal(clip().muted,false);
        assert.equal(clip().playbackRate,1);
        clip().currentTime = 40/24;
        $('versionA').onclick();
        assert.equal(current,81);
        assert.equal(start,64);
        assert.equal(end,96);
        assert.equal(clip().paused,false);
        assert.equal(media[1].paused,true);
        clip().currentTime=96/24;
        tick();
        assert.equal(current,64);
        $('listen').onclick();
        assert.ok(clip().paused && !loop);
        inspect(191);
        $('versionB').onclick();
        assert.equal(current,95);
        assert.equal(total,96);
        """,
        )

    def test_subtitle_preference_and_timing_only_export(self):
        cue = "1\n00:00:01,500 --> 00:00:02,000\nSECRET\n\n2\n00:00:02,250 --> 00:00:02,750\nREPLY\n"
        other = "00:00:00.000 --> 00:00:00.500\nSECRET"
        self.after.with_suffix(".zh.srt").write_text(cue, encoding="utf-8-sig")
        self.after.with_suffix(".srt").write_text(other)
        self.before.with_suffix(".fr-CA.srt").write_text(other)
        page = self.export()
        data = json.loads(re.search(r'id="meta">(.*?)</script>', page, re.DOTALL)[1])
        self.assertEqual(data["cues"], [[[0, 500]], [[1500, 2000], [2250, 2750]]])
        self.assertNotIn("SECRET", page)
        self.assertNotIn("REPLY", page)

    def test_invalid_sidecar_preserves_last_export(self):
        page = self.export()
        for content in ("bad", "00:00:00,000 --> 00:00:04,100\nToo long"):
            self.after.with_suffix(".srt").write_text(content)
            with self.assertRaisesRegex(ValueError, "字幕"):
                self.export()
            self.assertEqual(self.out.read_text(), page)

    @unittest.skipUnless(shutil.which("node"), "optional JS playback checks")
    def test_exchange_crosses_cut_on_independent_clocks(self):
        data = report() | {"reference_frames": 192, "frame_map": [n // 2 for n in range(193)]}
        self.before.with_suffix(".srt").write_text(
            "00:00:03,000 --> 00:00:04,000\nHello\n\n00:00:04,500 --> 00:00:05,500\nHi"
        )
        self.after.with_suffix(".en.srt").write_text(
            "00:00:01,500 --> 00:00:02,000\nHello\n\n00:00:02,250 --> 00:00:02,750\nHi"
        )
        with patch.object(finecut_review, "verify_movie"):
            finecut_review.build(self.before, self.after, data, self.out)
        self._run_player(
            self.out.read_text(),
            """
        assert.equal($('listen').textContent,'复听接话');
        $('listen').onclick();
        assert.equal(start,32);
        assert.equal(end,71);
        clip().currentTime = 60/24;
        tick();
        $('versionA').onclick();
        assert.equal(start,68);
        assert.equal(end,137);
        assert.equal(clip().playbackRate,1);
        assert.ok(!clip().muted && media[1].paused && media[1].muted);
        clip().currentTime = 137/24;
        tick();
        assert.equal(current,68);
        """,
        )

    @unittest.skipUnless(shutil.which("node"), "optional JS playback checks")
    def test_long_pause_and_silent_shot(self):
        self.after.with_suffix(".srt").write_text(
            "00:00:00,000 --> 00:00:00,250\nHello\n\n00:00:03,000 --> 00:00:04,000\nHi"
        )
        self._run_player(
            self.export(),
            """
        assert.equal($('listen').textContent,'循环听本镜');
        $('listen').onclick();
        assert.deepEqual([start,end],[32,48]);
        inspect(0);
        assert.equal($('listen').textContent,'复听本句');
        $('listen').onclick();
        assert.deepEqual([start,end],[0,11]);
        inspect(95);
        $('listen').onclick();
        assert.deepEqual([start,end],[68,96]);
        """,
        )

    @unittest.skipUnless(shutil.which("node"), "optional JS playback checks")
    def test_frame_step_selects_current_line_at_rounded_boundary(self):
        self.after.with_suffix(".srt").write_text(
            "00:00:01,000 --> 00:00:01,542\nHello\n\n00:00:01,542 --> 00:00:02,000\nHi"
        )
        self._run_player(
            self.export(),
            """
        inspect(36);
        assert.equal($('listen').textContent,'复听接话');
        $('nextFrame').onclick(); // F37 starts at 1541.66 ms, written as 1542 in SRT.
        assert.equal($('listen').textContent,'复听本句');
        $('listen').onclick();
        assert.deepEqual([start,end],[33,53]);
        """,
        )

    @unittest.skipUnless(shutil.which("node"), "optional JS playback checks")
    def test_switching_stepping_filter_and_loop_bounds(self):
        page = self.export()
        checks = """
        assert.equal(current,47);
        location.hash='#f=10';
        window.hashchange();
        assert.equal(current,10);
        assert.equal($('shotId').textContent,'A');
        location.hash='#f=999';
        window.hashchange();
        assert.equal(current,95);
        location.hash='#shot=A';
        window.hashchange();
        $('prevFrame').onclick();
        assert.equal(current,0);
        $('nextShot').onclick();
        assert.equal(current,47);
        $('nextFrame').onclick();
        assert.equal($('shotId').textContent,'C');
        $('play').onclick();
        media[1].currentTime = 2.75;
        $('versionA').onclick();
        assert.equal(media[0].currentTime,2.75);
        assert.equal(media[0].paused,false);
        assert.equal(media[1].paused,true);
        assert.equal(media[1].muted,true);
        $('audio').onclick();
        $('versionB').onclick();
        assert.ok(media.every(v => v.muted));
        $('filter').selectedIndex = 1;
        $('filter').onchange();
        assert.equal($('shot').children.length,2);
        inspect(0);
        assert.equal($('shotId').textContent,'A');
        $('nextShot').onclick();
        assert.equal(current,47);
        assert.equal($('shot').children.length,2);
        $('nextShot').onclick();
        $('prevShot').onclick();
        assert.equal(current,47);
        $('mode').value='in';
        $('handles').value='0.5';
        $('loop').onclick();
        assert.equal(current,20);
        assert.equal($('shotId').textContent,'B');
        clip().currentTime=44/24;
        tick();
        assert.equal(current,20);
        $('focus').onclick();
        assert.equal(current,47);
        assert.ok(clip().paused);
        $('nextShot').onclick();
        $('nextFrame').onclick();
        assert.equal(current,95);
        assert.equal($('clock').textContent,'00:00:03:23');
        """
        self._run_player(page, checks)
