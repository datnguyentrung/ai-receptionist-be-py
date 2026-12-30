"""Sinh dữ liệu nhiều vóc dáng: AP_SEOGI theo 4 động tác đầu Taegeuk 1, và JUCHUM_SEOGI.

python gen_varied.py <thư mục dữ liệu gốc> <thư mục datasets>

Chỉ sinh tấn: tay để tự nhiên, nhãn tay NONE.
"""

import math
import random
import sys
import zipfile
from pathlib import Path

import gen_juchum as gj
import pose_io as io

FPS = 30
CAM_DIST = 4.0  # m, camera cố định trước mặt
add, sub, mul, mix, ease = gj.add, gj.sub, gj.mul, gj.mix, gj.ease


def make_body(pose, n):
    """Người thứ n: đổi chiều cao, tỉ lệ chân/thân/tay và bề ngang (gầy đến đậm)."""
    b = gj.Body(pose)
    height = random.uniform(0.68, 1.15)  # trẻ em đến người cao
    legs, torso = random.uniform(0.92, 1.08), random.uniform(0.92, 1.08)
    wide = random.choice([random.uniform(0.88, 1.0), random.uniform(1.0, 1.12), random.uniform(1.18, 1.38)])
    arms = random.uniform(0.92, 1.08)
    b.thigh *= height * legs * random.uniform(0.97, 1.03)
    b.shank *= height * legs * random.uniform(0.97, 1.03)
    b.leg = b.thigh + b.shank
    b.floor = 0.996 * b.leg  # đứng thẳng chân
    b.hip *= height * wide
    b.foot_len *= height * random.uniform(0.94, 1.06)
    foot_scale = b.foot_len / ((math.dist(pose[29]["world"], pose[31]["world"]) + math.dist(pose[30]["world"], pose[32]["world"])) / 2)
    b.foot = {k: [mul(v, foot_scale) for v in f] for k, f in b.foot.items()}
    upper = {i: [v[0] * height * wide, v[1] * height * torso, v[2] * height] for i, v in b.upper.items()}
    for side, shoulder in ((0, 11), (1, 12)):
        for i in range(13 + side, 23, 2):  # khuỷu, cổ tay, bàn tay
            upper[i] = add(upper[shoulder], mul(sub(upper[i], upper[shoulder]), arms))
            upper[i][0] += (1 if side == 0 else -1) * max(wide - 1, 0) * 0.12  # người đậm: tay xa thân hơn
    b.upper = upper
    b.subject = f"GENP_{n:02d}"
    return b


def fwd(yaw):
    return [math.sin(math.radians(yaw)), 0.0, -math.cos(math.radians(yaw))]


def left(yaw):
    return [math.cos(math.radians(yaw)), 0.0, math.sin(math.radians(yaw))]


def render(body, state, cam_yaw, noise=0.00025):
    """state: feet{L,R} = (vị trí sàn, hướng), lift, hip_yaw, lean."""
    feet, lift, hy = state["feet"], state["lift"], state["hip_yaw"]
    centre = mul(add(feet["L"][0], feet["R"][0]), 0.5)
    hips = {k: mul(left(hy), out * body.hip / 2) for k, out in (("L", 1), ("R", -1))}
    reach = 0.997 * body.leg
    drop = body.floor
    if state.get("shift"):  # tấn trọng tâm lệch (ap kubi): vị trí và độ cao hông cho trước
        centre, drop = state["shift"]
    for k in "LR":  # hạ hông đủ để cả hai chân với tới sàn, không kéo dài xương
        h = sub(add(centre, hips[k]), feet[k][0])
        drop = min(drop, math.sqrt(max(reach**2 - h[0] ** 2 - h[2] ** 2, 0.05)))
    pelvis = [centre[0], body.floor - drop, centre[2]]  # sàn ở y = body.floor
    r, f = left(hy), fwd(hy)
    lean = state.get("lean", 0.0)
    pts = {}
    for i, v in body.upper.items():
        ahead, up = -v[2], -v[1]
        ahead, up = ahead * math.cos(lean) + up * math.sin(lean), up * math.cos(lean) - ahead * math.sin(lean)
        pts[i] = add(pelvis, add(add(mul(r, v[0]), mul(f, ahead)), [0.0, -up, 0.0]))
    for k, (hip_i, knee_i, ankle_i, heel_i, toe_i, out) in gj.LEGS.items():
        pos, yaw = feet[k]
        hip = add(pelvis, hips[k])
        ankle = [pos[0], body.floor - lift[k], pos[2]]
        pts[hip_i], pts[ankle_i] = hip, ankle
        pts[knee_i] = gj.knee_point(hip, ankle, body.thigh, body.shank, add(fwd(yaw), mul(left(yaw), out * 0.1)))
        for i, v in ((heel_i, body.foot[k][0]), (toe_i, body.foot[k][1])):
            pts[i] = add(ankle, add(mul(fwd(yaw), -v[2]), [0.0, v[1], 0.0]))
    # xoay theo góc đặt người so với camera
    c, s = math.cos(math.radians(cam_yaw)), math.sin(math.radians(cam_yaw))
    pts = {i: [p[0] * c - p[2] * s, p[1], p[2] * c + p[0] * s] for i, p in pts.items()}
    mid = mul(add(pts[23], pts[24]), 0.5)
    facing = fwd(hy + cam_yaw)
    out = {}
    for i in range(33):
        w = add(sub(pts[i], mid), [random.gauss(0, noise) for _ in range(3)])
        near = CAM_DIST / (CAM_DIST + pts[i][2])
        img = [0.5 + body.kx * pts[i][0] * near, 0.5 + body.ky * pts[i][1] * near, body.kx * w[2]]
        vis = body.pose[i]["vis"]
        side = 1 if i >= 11 and i % 2 else (-1 if i >= 11 else 0)  # +1 bên trái người tập
        if side and abs(facing[0]) > 0.6 and side * left(hy + cam_yaw)[2] > 0:
            vis *= random.uniform(0.55, 0.8)  # bên khuất sau thân
        out[i] = dict(img=img, world=w, vis=vis)
    return out


def taegeuk(body, n, cam_yaw, source, rounds=2):
    vid = f"GEN_TG1_{n:02d}"
    frames, poses = [], {}
    L = body.foot_len
    rest = 1.5 * L
    state = dict(
        feet={"L": (mul(left(0), rest / 2), 0.0), "R": (mul(left(0), -rest / 2), 0.0)},
        lift={"L": 0.0, "R": 0.0},
        hip_yaw=0.0,
    )
    events = 0

    def emit(label="NONE", side="NONE", phase="NONE", event=""):
        i = len(frames)
        fid = f"{vid}_{i:06d}"
        poses[fid] = render(body, state, cam_yaw)
        row = dict(frame_id=fid, video_id=vid, sequence_id=f"SEQ_{vid}", subject_id=body.subject,
                   frame_index=i, timestamp_ms=round(i * 1000 / FPS, 3), pose_detected="true",
                   stance_label=label, stance_side=side, stance_phase=phase, stance_event_id=event)
        for g in ("arm", "kick"):
            row.update({f"{g}_label": "NONE", f"{g}_side": "NONE", f"{g}_phase": "NONE", f"{g}_event_id": ""})
        row["source_video_ids"] = source
        frames.append(row)

    def hold(label, side, count):
        nonlocal events
        events += 1
        for j in range(count):
            emit(label, side, "EXECUTING" if j < 8 else "END", f"S{events:03d}")

    def move(mover, position, foot_yaw, pivot_yaw, hip_yaw, frames_count, turn=0):
        """Chân mover bước tới position; chân kia xoay tại chỗ. turn = -1: vòng quay sau qua bên phải."""
        pivot = "R" if mover == "L" else "L"
        start, p_yaw, h_yaw = state["feet"][mover], state["feet"][pivot][1], state["hip_yaw"]
        base = state["feet"][pivot][0]
        a, b = sub(start[0], base), sub(position, base)
        ra, rb = math.hypot(a[0], a[2]), math.hypot(b[0], b[2])
        ya, yb = io.yaw_of(a), io.yaw_of(b)
        sweep = -((ya - yb) % 360) if turn < 0 else io.wrap(yb - ya)
        for j in range(frames_count):
            t = (j + 1) / frames_count
            e = ease(t)
            if turn:
                radius = mix(ra, rb, e) * (1 - 0.35 * math.sin(math.pi * e))  # thu chân gần trụ khi quay
                pos = add(base, mul(fwd(ya + sweep * e), radius))
            else:
                pos = add(start[0], mul(sub(position, start[0]), e))
            turn_of = lambda x, y: x + ((-((x - y) % 360)) if turn < 0 else io.wrap(y - x)) * e
            state["feet"][mover] = (pos, turn_of(start[1], foot_yaw))
            state["feet"][pivot] = (base, turn_of(p_yaw, pivot_yaw))
            state["lift"][mover] = 0.05 * body.leg * math.sin(math.pi * t)
            state["hip_yaw"] = turn_of(h_yaw, hip_yaw)
            emit()
        state["lift"][mover] = 0.0

    def ap_seogi(front, heading, turn=0, speed=1.0):
        s = 1 if front == "L" else -1
        pivot = "R" if front == "L" else "L"
        length = L * random.uniform(1.85, 2.15)  # cổ chân -> cổ chân theo chiều dọc
        width = L * random.uniform(0.35, 0.65)  # mép trong hai bàn chân gần một đường thẳng
        target = add(state["feet"][pivot][0], add(mul(fwd(heading), length), mul(left(heading), s * width)))
        count = max(8, int(random.randint(14, 24) * speed * (1.5 if turn else 1.0)))
        move(front, target, heading, heading - s * random.uniform(25, 33), heading - s * random.uniform(10, 30), count, turn)
        hold("AP_SEOGI", "LEFT" if s > 0 else "RIGHT", random.randint(18, 45))

    speed = random.uniform(0.7, 1.4)
    for _ in range(rounds):
        hold("NARANHI_SEOGI", "NONE", random.randint(25, 45))
        ap_seogi("L", 90, speed=speed)  # 1: quay trái
        ap_seogi("R", 90, speed=speed)  # 2: tiến
        ap_seogi("R", -90, turn=-1, speed=speed)  # 3: quay sau
        ap_seogi("L", -90, speed=speed)  # 4: tiến
        # về tấn chuẩn bị, quay mặt ra trước
        target = add(state["feet"]["R"][0], mul(left(0), rest))
        move("L", target, 0.0, 0.0, 0.0, int(24 * speed))
        hold("NARANHI_SEOGI", "NONE", random.randint(15, 30))
        # lùi dần về giữa sân trong lúc đứng nghỉ
        centre = mul(add(state["feet"]["L"][0], state["feet"]["R"][0]), 0.5)
        for j in range(30):
            for k in "LR":
                pos, yaw = state["feet"][k]
                state["feet"][k] = (sub(pos, mul(centre, 1 / (30 - j) if j < 30 else 0)), yaw)
            centre = mul(add(state["feet"]["L"][0], state["feet"]["R"][0]), 0.5)
            emit()
    return frames, poses


def save(root, name, frames, poses):
    io.write(root / name, frames, poses)
    with zipfile.ZipFile(root / f"{name}.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("dataset_frames.csv", "pose_landmarks.csv"):
            z.write(root / name / f, f)
    events = {(r["video_id"], r["stance_event_id"]) for r in frames if r["stance_event_id"]}
    print(name, len(frames), "frame,", len(events), "event")


def main(src, root):
    random.seed(7)
    root = Path(root)
    frames, poses = io.read(src)
    source = frames[0]["video_id"]
    ready = [f for f in frames if f["stance_label"] == "NARANHI_SEOGI" and f["frame_id"] in poses]
    base = poses[ready[len(ready) // 2]["frame_id"]]

    out_f, out_p = [], {}
    for n in range(1, 25):
        cam_yaw = random.choice([0] * 5 + [45, -45, 135, -135, 180, 90, -90])
        f, p = taegeuk(make_body(base, n), n, cam_yaw + random.uniform(-8, 8), source)
        out_f += f
        out_p.update(p)
    save(root, "gen-apseogi-taegeuk1", out_f, out_p)

    out_f, out_p = [], {}
    for n in range(1, 13):
        body = make_body(base, n)
        f, p = gj.sequence(body, n, random.choice([0, 0, 45, -45, 90, -90]), source, reps=4)
        for row in f:  # mã riêng để không trùng với gen-juchum-trial
            old = row["frame_id"]
            for key in ("frame_id", "video_id", "sequence_id"):
                row[key] = row[key].replace("GEN_JUCHUM_", "GEN_JUCHUMV_")
            row["subject_id"] = body.subject
            out_p[row["frame_id"]] = p[old]
        out_f += f
    save(root, "gen-juchum-bodies", out_f, out_p)


if __name__ == "__main__":
    main(*sys.argv[1:3])
