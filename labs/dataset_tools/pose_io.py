"""Đọc/ghi dataset khung xương (dataset_frames.csv + pose_landmarks.csv). Chỉ dùng thư viện chuẩn."""

import csv
import math
from pathlib import Path

POSE_COLS = ["frame_id", "landmark_index", "x", "y", "z", "world_x", "world_y", "world_z", "visibility"]
L_HIP, R_HIP, L_KNEE, R_KNEE, L_ANKLE, R_ANKLE = 23, 24, 25, 26, 27, 28
L_HEEL, R_HEEL, L_TOE, R_TOE = 29, 30, 31, 32


def read(folder):
    """Trả về (frames, poses). poses[frame_id][i] = dict có img, world (list 3 số) và vis."""
    folder = Path(folder)
    with open(folder / "dataset_frames.csv", encoding="utf-8-sig", newline="") as f:
        frames = list(csv.DictReader(f))
    poses = {}
    with open(folder / "pose_landmarks.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if "null" in r.values() or "" in (r["world_x"], r["world_y"], r["world_z"]):
                continue
            poses.setdefault(r["frame_id"], {})[int(r["landmark_index"])] = dict(
                img=[float(r[k]) for k in ("x", "y", "z")],
                world=[float(r[k]) for k in ("world_x", "world_y", "world_z")],
                vis=float(r["visibility"]),
            )
    return frames, {k: v for k, v in poses.items() if len(v) == 33}


def write(folder, frames, poses):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "dataset_frames.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(frames[0]))
        w.writeheader()
        w.writerows(frames)
    with open(folder / "pose_landmarks.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(POSE_COLS)
        for fr in frames:
            pose = poses.get(fr["frame_id"])
            if pose:
                for i in range(33):
                    p = pose[i]
                    w.writerow([fr["frame_id"], i, *(f"{v:.6f}" for v in (*p["img"], *p["world"], p["vis"]))])


def solve(a, b):
    """Giải hệ tuyến tính nhỏ bằng khử Gauss."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c and m[c][c]:
                k = m[r][c] / m[c][c]
                m[r] = [x - k * y for x, y in zip(m[r], m[c])]
    return [m[i][n] / m[i][i] if m[i][i] else 0.0 for i in range(n)]


def fit_line(xs, ys):
    """y = k*x + c theo bình phương tối thiểu."""
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    var = sum((x - mx) ** 2 for x in xs)
    k = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var if var else 0.0
    return k, my - k * mx


def yaw_of(v):
    """Góc quanh trục đứng (độ). 0 = hướng về camera, dương = về +x (bên trái người tập)."""
    return math.degrees(math.atan2(v[0], -v[2]))


def wrap(deg):
    return (deg + 180) % 360 - 180
