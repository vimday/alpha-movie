"""Media checks shared by teaser edits and in-person opening tests."""

import hashlib
import json
import re
import subprocess
from fractions import Fraction

from audience import require


def probe(path):
    command = ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)]
    streams = json.loads(subprocess.check_output(command))["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    require(video and audio, f"{path} 需要画面和声音")
    return video, audio


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args], check=True)


def verify(path, fps, total, length):
    video, audio = probe(path)
    require(
        int(video["nb_frames"]) == total
        and Fraction(video["avg_frame_rate"]) == fps
        and abs(float(audio["duration"]) - total / fps) < 1 / fps,
        f"{path} 成片帧数或音画时长异常",
    )
    # Decode and hash actual output, not the inputs to the encoder.
    hashes = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-filter_complex",
            (
                f"[0:v:0]split[h][b];[h]trim=end_frame={length}[hook];"
                f"[b]trim=start_frame={length},setpts=PTS-STARTPTS[body]"
            ),
            "-map",
            "[hook]",
            "-map",
            "[body]",
            "-map",
            "0:a:0",
            "-f",
            "streamhash",
            "-hash",
            "sha256",
            "-",
        ],
        text=True,
    )
    # streamhash v1 reports the media type, v2 the byte count. Maps above fix stream order.
    tracks = dict(
        re.findall(r"^([012]),[^,\n]+,\s*(?:SHA256=)?([a-f0-9]{64})$", hashes, re.MULTILINE)
    )
    require(set(tracks) == {"0", "1", "2"}, f"{path} 未能验证音画")
    return tracks["0"], tracks["1"], tracks["2"]
