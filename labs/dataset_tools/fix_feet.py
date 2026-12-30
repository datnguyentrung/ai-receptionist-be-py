"""Chỉnh hướng bàn chân theo chuẩn tấn: xoay gót và mũi chân quanh cổ chân (giữ nguyên chiều dài bàn chân).

python fix_feet.py <thư mục gốc> <thư mục kết quả>
"""

import itertools
import math
import statistics
import sys

import pose_io as io

FEET = {"L": (io.L_ANKLE, io.L_HEEL, io.L_TOE, 1), "R": (io.R_ANKLE, io.R_HEEL, io.R_TOE, -1)}


def targets(label, side):
    """Góc mở mũi chân (độ, dương = mở ra ngoài) theo chuẩn. None = không chỉnh."""
    front = {"LEFT": "L", "RIGHT": "R"}.get(side)
    back = {"L": "R", "R": "L"}.get(front)
    if label in ("MOA_SEOGI", "NARANHI_SEOGI", "JUCHUM_SEOGI"):
        return {"L": 0, "R": 0}
    if not front:
        return {"L": None, "R": None}
    if label in ("AP_SEOGI", "AP_KUBI", "BEOM_SEOGI"):
        return {front: 0, back: 30}
    if label == "DWIT_KUBI":
        return {front: 0, back: 90}
    if label == "YOP_SEOGI":  # side = bàn chân xoay sang bên
        return {front: 90, back: 0}
    if label == "HAKDARI_SEOGI":  # side = chân nâng; chỉ chỉnh chân trụ
        return {front: None, back: 0}
    return {"L": None, "R": None}


def rotate(pose, ankle, idx, deg):
    a = pose[ankle]["world"]
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    for i in idx:
        x, z = pose[i]["world"][0] - a[0], pose[i]["world"][2] - a[2]
        pose[i]["world"][0] = a[0] + x * c - z * s
        pose[i]["world"][2] = a[2] + z * c + x * s


def main(src, dst):
    frames, poses = io.read(src)
    delta = {k: [None] * len(frames) for k in FEET}
    key = lambda p: (p[1]["stance_label"], p[1]["stance_side"], p[1]["stance_event_id"])
    for (label, side, _), group in itertools.groupby(enumerate(frames), key=key):
        if label in ("", "NONE", "IDK"):
            continue
        group = list(group)
        for k, (_, heel, toe, out) in FEET.items():
            want = targets(label, side)[k]
            for i, fr in group:
                p = poses.get(fr["frame_id"])
                if not p:
                    continue
                now = io.yaw_of([t - h for t, h in zip(p[toe]["world"], p[heel]["world"])])
                delta[k][i] = 0.0 if want is None else io.wrap(out * want - now)

    # Đoạn chuyển tiếp: nội suy góc chỉnh giữa hai tấn để bàn chân không giật.
    for k, d in delta.items():
        known = [i for i, v in enumerate(d) if v is not None]
        for i in range(len(d)):
            if d[i] is None:
                a = max((j for j in known if j < i), default=None)
                b = min((j for j in known if j > i), default=None)
                if a is None or b is None:
                    d[i] = d[b if a is None else a]
                else:
                    t = (i - a) / (b - a)
                    d[i] = d[a] + io.wrap(d[b] - d[a]) * t
        # làm mượt 5 frame
        delta[k] = [statistics.fmean(d[max(0, i - 2) : i + 3]) for i in range(len(d))]

    for i, fr in enumerate(frames):
        pose = poses.get(fr["frame_id"])
        if not pose:
            fr["pose_detected"] = "False"  # thiếu toạ độ: notebook sẽ dừng nếu vẫn ghi True
            continue
        # ánh xạ tuyến tính world -> ảnh của frame này, để cập nhật toạ độ ảnh cho điểm bị xoay
        rows = [[*p["world"], 1.0] for p in pose.values()]
        ata = [[sum(r[a] * r[b] for r in rows) for b in range(4)] for a in range(4)]
        coef = [io.solve(ata, [sum(r[a] * p["img"][j] for r, p in zip(rows, pose.values())) for a in range(4)]) for j in range(3)]
        for k, (ankle, heel, toe, _) in FEET.items():
            before = {n: pose[n]["world"][:] for n in (heel, toe)}
            rotate(pose, ankle, (heel, toe), delta[k][i])
            for n in (heel, toe):
                move = [a - b for a, b in zip(pose[n]["world"], before[n])]
                pose[n]["img"] = [v + sum(c * m for c, m in zip(coef[j][:3], move)) for j, v in enumerate(pose[n]["img"])]
    io.write(dst, frames, poses)
    print("đã ghi", dst, len(frames), "frame")


if __name__ == "__main__":
    main(*sys.argv[1:3])
