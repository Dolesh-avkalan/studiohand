# SPDX-License-Identifier: GPL-3.0-or-later
"""Job encode_mp4: encode a PNG/JPG frame sequence in the project folder to an mp4.

  job encode_mp4 --args "--frames @/renders/shot/f_%04d.png --start 1 --end 360
                         --out @/final/shot.mp4 [--fps 24] [--crf 16]"

H.264, yuv420p, with ffmpeg on PATH. Checks first that every frame from --start
to --end exists and lists the missing ones (it encodes nothing then), so a gap
never goes unnoticed. Writes only --out (inside the project folder).
"""
import argparse
import os
import shutil
import subprocess
import sys


def missing_frames(pattern, start, end):
    return [i for i in range(start, end + 1) if not os.path.isfile(pattern % i)]


def ffmpeg_cmd(ff, pattern, start, end, out, fps, crf):
    return [ff, "-y", "-v", "error", "-framerate", str(fps), "-start_number", str(start),
            "-i", pattern, "-frames:v", str(end - start + 1), "-c:v", "libx264",
            "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart", out]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True, help="printf pattern, e.g. .../f_%%04d.png")
    ap.add_argument("--start", type=int, required=True)
    ap.add_argument("--end", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--crf", type=int, default=16)
    a = ap.parse_args(argv)
    if "%" not in a.frames:
        print("--frames needs a printf pattern such as f_%04d.png")
        return 2
    if a.end < a.start:
        print("--end is before --start")
        return 2
    miss = missing_frames(a.frames, a.start, a.end)
    if miss:
        print(f"{len(miss)} frame(s) missing, nothing encoded: {miss[:50]}")
        return 3
    ff = shutil.which("ffmpeg")
    if not ff:
        print("ffmpeg is not on PATH")
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    print(f"encoding {a.end - a.start + 1} frames at {a.fps} fps -> {a.out}")
    p = subprocess.run(ffmpeg_cmd(ff, a.frames, a.start, a.end, a.out, a.fps, a.crf))
    if p.returncode == 0:
        print(f"done: {a.out} ({os.path.getsize(a.out) / 2**20:.1f} MB)")
    else:
        print(f"ffmpeg failed with exit code {p.returncode}")
    return p.returncode


if __name__ == "__main__":
    sys.exit(main())
