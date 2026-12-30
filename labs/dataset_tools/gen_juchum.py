"""Sinh thử chuỗi JUCHUM_SEOGI từ thân trên của một frame NARANHI trong dữ liệu gốc.

python gen_juchum.py <thư mục gốc> <thư mục kết quả>

Chân được dựng bằng IK hai khúc: giữ nguyên chiều dài đùi/cẳng, bàn chân đặt trên sàn, mũi chân hướng thẳng.
"""

import math
import random
import sys

import pose_io as io

FPS = 30
LEGS = {"L": (23, 25, 27, 29, 31, 1), "R": (24, 26, 28, 30, 32, -1)}
add = lambda a, b: [x + y for x, y in zip(a, b)]
sub = lambda a, b: [x - y for x, y in zip(a, b)]
mul = lambda a, k: [x * k for x in a]
dot = lambda a, b: sum(x * y for x, y in zip(a, b))
unit = lambda a: mul(a, 1 / (math.sqrt(dot(a, a)) or 1))
ease = lambda t: t * t * (3 - 2 * t)
mix = lambda a, b, t: a + (b - a) * t


def knee_point(hip, ankle, thigh, shank, pole):
    """Vị trí đầu gối; pole là hướng gối đẩy ra."""
    axis = sub(ankle, hip)
    d = min(math.sqrt(dot(axis, axis)), thigh + shank - 1e-4)
    axis = unit(axis)
    a = (thigh**2 - shank**2 + d**2) / (2 * d)
    side = unit(sub(pole, mul(axis, dot(pole, axis))))
    return add(add(hip, mul(axis, a)), mul(side, math.sqrt(max(thigh**2 - a**2, 0))))


class Body:
    def __init__(self, pose):
        w = [pose[i]["world"] for i in range(33)]
        self.pose = pose
        self.mid = mul(add(w[23], w[24]), 0.5)
        self.hip = math.dist(w[23], w[24])
        self.thigh = (math.dist(w[23], w[25]) + math.dist(w[24], w[26])) / 2
        self.shank = (math.dist(w[25], w[27]) + math.dist(w[26], w[28])) / 2
        self.leg = self.thigh + self.shank
        self.foot_len = (math.dist(w[29], w[31]) + math.dist(w[30], w[32])) / 2  # gót -> mũi, như web đang đo
        self.upper = {i: sub(w[i], self.mid) for i in range(23)}
        # bàn chân: gót và mũi so với cổ chân, chiếu về hướng thẳng trước mặt
        self.foot = {}
        for k, (_, _, ankle, heel, toe, _) in LEGS.items():
            self.foot[k] = []
            for i in (heel, toe):
                v = sub(w[i], w[ankle])
                along = math.hypot(v[0], v[2]) * (1 if i == toe else -1)
                self.foot[k].append([0.0, v[1], -along])
        # ánh xạ world -> ảnh (camera cố định), theo trục đứng và ngang
        self.ky, _ = io.fit_line([p[1] for p in w], [pose[i]["img"][1] for i in range(33)])
        self.kx, _ = io.fit_line([p[0] for p in w], [pose[i]["img"][0] for i in range(33)])
        self.floor = max(w[27][1], w[28][1]) - self.mid[1]  # cổ chân thấp hơn hông bao nhiêu khi đứng


def frame_pose(body, feet, lift, drop, lean, sway, yaw, noise, cam):
    """feet: x cổ chân trái/phải (m, so với tâm sân); lift: độ nhấc từng chân."""
    cx = (feet["L"] + feet["R"]) / 2
    stand_y = body.floor
    half = (feet["L"] - feet["R"]) / 2 - body.hip / 2
    straight = math.sqrt(max((0.995 * body.leg) ** 2 - half**2, 0.01))  # hông cao nhất khi chân mở rộng
    pelvis = [cx + sway, max(drop * body.leg, stand_y - straight), 0.0]  # sàn ở y = stand_y
    pts = {}
    c, s = math.cos(lean), math.sin(lean)
    for i, v in body.upper.items():
        pts[i] = add(pelvis, [v[0], v[1] * c - v[2] * s, v[2] * c + v[1] * s])
    for k, (hip_i, knee_i, ankle_i, heel_i, toe_i, out) in LEGS.items():
        hip = add(pelvis, [out * body.hip / 2, 0.0, 0.0])
        ankle = [feet[k], stand_y - lift[k], 0.0]
        pts[hip_i] = hip
        pts[knee_i] = knee_point(hip, ankle, body.thigh, body.shank, [out * 0.12, 0.0, -1.0])
        pts[ankle_i] = ankle
        pts[heel_i] = add(ankle, body.foot[k][0])
        pts[toe_i] = add(ankle, body.foot[k][1])
    # xoay cả người quanh trục đứng rồi đưa gốc về giữa hai hông
    c, s = math.cos(yaw), math.sin(yaw)
    pts = {i: [p[0] * c - p[2] * s, p[1], p[2] * c + p[0] * s] for i, p in pts.items()}
    mid = mul(add(pts[23], pts[24]), 0.5)
    out = {}
    for i in range(33):
        w = add(sub(pts[i], mid), [random.gauss(0, noise) for _ in range(3)])
        img = [cam[0] + body.kx * pts[i][0], cam[1] + body.ky * pts[i][1], body.kx * w[2]]
        out[i] = dict(img=img, world=w, vis=body.pose[i]["vis"])
    return out


def sequence(body, number, yaw_deg, source, reps=6):
    vid = f"GEN_JUCHUM_{number:02d}"
    frames, poses = [], {}
    rest = body.foot_len * 1.5  # khoảng cách hai cổ chân ở tấn chuẩn bị
    feet = {"L": rest / 2, "R": -rest / 2}
    lift = {"L": 0.0, "R": 0.0}
    drop = lean = 0.0
    yaw = math.radians(yaw_deg)
    cam = (0.5, 0.55)
    phase = random.random() * 6.28

    def emit(label="NONE", side="NONE", ph="NONE", event=""):
        i = len(frames)
        fid = f"{vid}_{i:06d}"
        t = i / FPS
        sway = 0.006 * math.sin(2 * math.pi * 0.35 * t + phase)
        poses[fid] = frame_pose(body, feet, lift, drop, lean, sway, yaw, 0.00025, cam)
        row = dict(frame_id=fid, video_id=vid, sequence_id=f"SEQ_{vid}", subject_id="GENP_01",
                   frame_index=i, timestamp_ms=round(i * 1000 / FPS, 3), pose_detected="true",
                   stance_label=label, stance_side=side, stance_phase=ph, stance_event_id=event)
        for g in ("arm", "kick"):
            row.update({f"{g}_label": "NONE", f"{g}_side": "NONE", f"{g}_phase": "NONE", f"{g}_event_id": ""})
        row["source_video_ids"] = source
        frames.append(row)

    for _ in range(random.randint(20, 40)):
        emit()
    for rep in range(reps):
        foot = random.choice("LR")
        out = 1 if foot == "L" else -1
        start = dict(feet)
        width = body.foot_len * random.uniform(2.35, 2.65)  # cổ chân tới cổ chân = 2,5 bàn chân
        depth = random.uniform(0.16, 0.28)  # hạ hông so với chiều dài chân
        tilt = math.radians(random.uniform(-2, 5))
        n = random.randint(14, 28)
        # bước một chân sang ngang rồi hạ trọng tâm
        for j in range(n):
            t = (j + 1) / n
            step = min(t / 0.7, 1.0)
            feet[foot] = mix(start[foot], start["R" if foot == "L" else "L"] + out * width, ease(step))
            lift[foot] = 0.06 * math.sin(math.pi * step)
            drop = depth * ease(max((t - 0.3) / 0.7, 0.0))
            lean = tilt * ease(t)
            emit()
        event = f"S{rep + 1:03d}"
        hold = random.randint(30, 60)
        for j in range(hold):
            emit("JUCHUM_SEOGI", "NONE", "EXECUTING" if j < 8 else "END", event)
        # thu chân vừa bước về
        start = dict(feet)
        n = random.randint(14, 26)
        for j in range(n):
            t = (j + 1) / n
            step = max((t - 0.3) / 0.7, 0.0)
            feet[foot] = mix(start[foot], start["R" if foot == "L" else "L"] + out * rest, ease(step))
            lift[foot] = 0.06 * math.sin(math.pi * step)
            drop = depth * (1 - ease(min(t / 0.6, 1.0)))
            lean = tilt * (1 - ease(t))
            emit()
        for _ in range(random.randint(10, 30)):
            emit()
        # về giữa sân từ từ trong lúc đứng nghỉ
        centre = (feet["L"] + feet["R"]) / 2
        feet = {k: v - centre for k, v in feet.items()}
        cam = (cam[0] + body.kx * centre * math.cos(yaw), cam[1])
    return frames, poses


def main(src, dst):
    random.seed(42)
    frames, poses = io.read(src)
    base = [f for f in frames if f["stance_label"] == "NARANHI_SEOGI" and f["frame_id"] in poses]
    body = Body(poses[base[len(base) // 2]["frame_id"]])
    all_frames, all_poses = [], {}
    for number, yaw in enumerate((0, 45, -45), 1):
        f, p = sequence(body, number, yaw, frames[0]["video_id"])
        all_frames += f
        all_poses.update(p)
    io.write(dst, all_frames, all_poses)
    print("đã ghi", dst, len(all_frames), "frame")


if __name__ == "__main__":
    main(*sys.argv[1:3])
