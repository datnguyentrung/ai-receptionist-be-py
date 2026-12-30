"""Tạo bản sao của các video thật dùng để train, có mất frame và che khớp. Nhãn giữ nguyên.

python gen_occlusion.py <bộ gộp 11 bộ thật> <thư mục datasets>
"""

import math
import random
import sys
from pathlib import Path

import gen_taegeuk1 as tg
import gen_varied as gv
import pose_io as io

TO_KHAC = {"AP_KKOA_SEOGI", "DWIT_KKOA_SEOGI", "HAKDARI_SEOGI"}  # giống STANCE_TO_KHAC của notebook
LIMBS = [[13, 15, 17, 19, 21], [14, 16, 18, 20, 22], [25, 27, 29, 31], [26, 28, 30, 32]]
KEEP = 60  # 2 giây đầu dùng để hiệu chỉnh tỉ lệ, không làm hỏng


def occlude(seq):
    n = len(seq)
    for _ in range(max(2, n // 200)):
        limb = random.choice(LIMBS)
        a = random.randrange(KEEP, n)
        length = min(random.randint(9, 60), n - a)
        offset = {i: [random.gauss(0, 0.05) for _ in range(3)] for i in limb}
        low = random.uniform(0.1, 0.4)
        for j in range(length):
            pose = seq[a + j]
            if not pose:
                continue
            ramp = math.sin(math.pi * (j + 0.5) / length)
            for i in limb:
                p = pose[i]
                move = [v * ramp + random.gauss(0, 0.004) for v in offset[i]]
                p["world"] = [w + m for w, m in zip(p["world"], move)]
                p["img"] = [p["img"][0] + move[0] * 0.3, p["img"][1] + move[1] * 0.5, p["img"][2]]
                p["vis"] *= low


def main(real, root):
    random.seed(31)
    frames, poses = io.read(real)
    videos = {}
    for f in frames:
        if f["video_id"] not in tg.HELD_OUT and not f["video_id"].startswith("GEN_"):
            videos.setdefault(f["video_id"], []).append(f)
    out_f, out_p = [], {}
    for n, (video, rows) in enumerate(sorted(videos.items()), 1):
        rows.sort(key=lambda f: int(f["frame_index"]))
        vid = f"GEN_OCC_{n:02d}"
        seq = [{i: dict(p) for i, p in poses[f["frame_id"]].items()} if f["frame_id"] in poses else None for f in rows]
        occlude(seq)
        lost = 0
        while lost < 0.08 * len(seq):  # khoảng 8% frame mất hẳn, theo từng đoạn ngắn
            a = random.randrange(KEEP, len(seq))
            for j in range(a, min(a + random.randint(1, 12), len(seq))):
                lost += seq[j] is not None
                seq[j] = None
        for k, (f, pose) in enumerate(zip(rows, seq)):
            fid = f"{vid}_{k:06d}"
            row = dict(f, frame_id=fid, video_id=vid, sequence_id=f"SEQ_{vid}", frame_index=k,
                       pose_detected="true" if pose else "false", source_video_ids=video)
            if row["stance_label"] in TO_KHAC:
                row.update(stance_label="KHAC", stance_side="NONE")
            out_f.append(row)
            if pose:
                out_p[fid] = pose
        # notebook bắt mã event của dữ liệu GEN_ phải liên tiếp: mỗi đoạn liền nhau một mã riêng
        mine = out_f[-len(rows):]
        for g in ("stance", "arm", "kick"):
            count, previous = 0, None
            for row in mine:
                key = row[g + "_event_id"]
                if key and key != previous:
                    count += 1
                previous = key
                if key:
                    row[g + "_event_id"] = f"{g[0].upper()}{count:03d}"
        print(vid, "<-", video[:40], len(rows), "frame")
    gv.save(Path(root), "gen-occlusion", out_f, out_p)


if __name__ == "__main__":
    main(*sys.argv[1:3])
