"""Sinh đủ mẫu BEOM_SEOGI (cân bằng trái/phải), dùng lại bộ máy của gen_stances.

python gen_beom.py <bộ gộp 11 bộ thật> <thư mục datasets>
"""

import random
import sys
from pathlib import Path

import gen_stances as gs
import gen_taegeuk1 as tg
import gen_varied as gv
import pose_io as io


def main(real, root):
    random.seed(41)
    frames, poses = io.read(real)
    ready = [f for f in frames if f["stance_label"] == "NARANHI_SEOGI" and f["video_id"] not in tg.HELD_OUT and f["frame_id"] in poses]
    start = ready[len(ready) // 2]
    base = poses[start["frame_id"]]
    clips = tg.load_clips(real)
    source = ";".join(sorted({start["video_id"], *(c[2] for v in clips.values() for c in v)}))
    plan = [("BEOM_SEOGI", "LEFT"), ("BEOM_SEOGI", "RIGHT")] * 4
    out_f, out_p = [], {}
    for n in range(1, 29):
        cam_yaw = random.choice([0] * 4 + [45, -45, 90, -90, 135, -135, 180]) + random.uniform(-10, 10)
        f, p = gs.perform(gv.make_body(base, n), n, cam_yaw, clips, source, plan, "GEN_BEOM")
        out_f += f
        out_p.update(p)
    gv.save(Path(root), "gen-beom", out_f, out_p)


if __name__ == "__main__":
    main(*sys.argv[1:3])
