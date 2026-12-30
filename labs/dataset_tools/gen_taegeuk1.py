"""Sinh trọn bài Taegeuk 1 (Il Jang) với tấn, tay, đá cho nhiều vóc dáng.

python gen_taegeuk1.py <bộ 10 tấn đã sửa> <bộ gộp 11 bộ thật> <thư mục datasets>

Tấn dựng theo chuẩn (IK); đòn tay và đá ap chagi lấy quỹ đạo từ các video thật rồi áp lên từng vóc dáng.
Không dùng 2 video kiểm thử và video chọn model làm nguồn.
"""

import csv
import math
import random
import sys
from pathlib import Path

import gen_juchum as gj
import gen_varied as gv
import pose_io as io

add, sub, mul, mix, ease, unit, dot = gj.add, gj.sub, gj.mul, gj.mix, gj.ease, gj.unit, gj.dot
fwd, left = gv.fwd, gv.left
HELD_OUT = {"V1VVXNEFT3B", "V1VW1TCB803", "V1VW2EDQB2A"}
ARM_BONES = [(11, 13), (13, 15), (15, 17), (15, 19), (15, 21), (12, 14), (14, 16), (16, 18), (16, 20), (16, 22)]
VAULT_ARM = {"DO_HA": "ARAE_MAKKI", "DO_TRUNG": "MOMTONG_MAKKI", "DO_THUONG": "OLGUL_MAKKI", "DAM": "MOMTONG_JIREUGI"}

# (chân bước | None, hướng, chiều quay, tấn, đòn tay, bên tay, chân đá)   hướng: 0 = về camera, + = bên trái người tập
FORM = [
    ("L", 90, 0, "AP_SEOGI", "DO_HA", "LEFT", None),
    ("R", 90, 0, "AP_SEOGI", "DAM", "RIGHT", None),
    ("R", -90, -1, "AP_SEOGI", "DO_HA", "RIGHT", None),
    ("L", -90, 0, "AP_SEOGI", "DAM", "LEFT", None),
    ("L", 0, 0, "AP_KUBI", "DO_HA", "LEFT", None),
    (None, 0, 0, "AP_KUBI", "DAM", "RIGHT", None),
    ("R", -90, 0, "AP_SEOGI", "DO_TRUNG", "LEFT", None),
    ("L", -90, 0, "AP_SEOGI", "DAM", "RIGHT", None),
    ("L", 90, 1, "AP_SEOGI", "DO_TRUNG", "RIGHT", None),
    ("R", 90, 0, "AP_SEOGI", "DAM", "LEFT", None),
    ("R", 0, 0, "AP_KUBI", "DO_HA", "RIGHT", None),
    (None, 0, 0, "AP_KUBI", "DAM", "LEFT", None),
    ("L", 90, 0, "AP_SEOGI", "DO_THUONG", "LEFT", None),
    ("R", 90, 0, "AP_SEOGI", "DAM", "RIGHT", "R"),
    ("R", -90, -1, "AP_SEOGI", "DO_THUONG", "RIGHT", None),
    ("L", -90, 0, "AP_SEOGI", "DAM", "LEFT", "L"),
    ("L", -180, 0, "AP_KUBI", "DO_HA", "LEFT", None),
    ("R", -180, 0, "AP_KUBI", "DAM", "RIGHT", None),
]


def local(v, yaw):
    """Vector world -> (ngang trái, lên, trước) theo hướng người."""
    return [dot(v, left(yaw)), -v[1], dot(v, fwd(yaw))]


def world(v, yaw):
    r = add(mul(left(yaw), v[0]), mul(fwd(yaw), v[2]))
    return [r[0], -v[1], r[2]]


def body_yaw(w, a, b):
    d = sub(w[a], w[b])  # phải -> trái
    return math.degrees(math.atan2(d[2], d[0]))


def load_clips(folder):
    frames, poses = io.read(folder)
    events = {}
    for f in frames:
        if f["video_id"] in HELD_OUT or f["frame_id"] not in poses:
            continue
        for g in ("arm", "kick"):
            if f[g + "_event_id"]:
                events.setdefault((g, f["video_id"], f[g + "_event_id"], f[g + "_label"], f[g + "_side"]), []).append(f)
    clips = {}
    for (g, video, _, label, side), rows in events.items():
        if not 8 <= len(rows) <= 180 or side not in ("LEFT", "RIGHT"):
            continue
        seq, phases = [], []
        for f in rows:
            w = {i: p["world"] for i, p in poses[f["frame_id"]].items()}
            if g == "arm":
                yaw = body_yaw(w, 11, 12)
                seq.append({b: unit(local(sub(w[b[1]], w[b[0]]), yaw)) for b in ARM_BONES})
            else:
                yaw = body_yaw(w, 23, 24)
                k = 0 if side == "LEFT" else 1
                seq.append([unit(local(sub(w[b], w[a]), yaw)) for a, b in ((23 + k, 25 + k), (25 + k, 27 + k), (29 + k, 31 + k))])
            phases.append(f[g + "_phase"])
        if good(label, side, seq):
            clips.setdefault((label, side), []).append((seq, phases, video))
    return clips


def good(label, side, seq):
    """Loại đoạn mà tư thế cuối (hoặc đỉnh đá) không đúng hình kỹ thuật."""
    if label == "AP_CHAGI":  # đùi gần ngang và cẳng chân vươn ra trước
        smooth = all(dot(x[i], y[i]) > 0.8 for x, y in zip(seq, seq[1:]) for i in (0, 1))  # bỏ đoạn bắt khớp bị nhảy
        return smooth and all(shin[1] < 0.75 for _, shin, _ in seq) and any(thigh[1] > -0.35 and shin[2] > 0.5 for thigh, shin, _ in seq)
    k = 0 if side == "LEFT" else 1
    if label not in VAULT_ARM:
        return False
    upper, fore = seq[-1][ARM_BONES[5 * k]], seq[-1][ARM_BONES[5 * k + 1]]
    wrist = add(mul(upper, 0.55), mul(fore, 0.45))  # (ngang, lên, trước) so với vai
    if label == "DO_HA":
        return wrist[1] < -0.55 and wrist[2] > 0.1
    if label == "DAM":
        return wrist[2] > 0.7 and abs(wrist[1]) < 0.5
    if label == "DO_THUONG":
        return wrist[1] > 0.15
    if label == "DO_TRUNG":
        return -0.55 < wrist[1] < 0.35 and wrist[2] > 0.15
    return False


def at(seq, t):
    """Phần tử tại vị trí tương đối t (0..1)."""
    return seq[min(int(t * len(seq)), len(seq) - 1)]


def pitch(v, a, b, yaw):
    """Xoay v quanh trục ngang của người theo góc nghiêng từ hướng a sang hướng b (liên tục kể cả khi gần 180°)."""
    la, lb, lv = local(a, yaw), local(b, yaw), local(v, yaw)
    t = math.atan2(lb[1], lb[2]) - math.atan2(la[1], la[2])
    c, s = math.cos(t), math.sin(t)
    return world([lv[0], lv[1] * c + lv[2] * s, lv[2] * c - lv[1] * s], yaw)


def between(seq, t):
    """Nội suy giữa hai frame mẫu để chân đá không giật khi kéo giãn thời gian."""
    x = t * (len(seq) - 1)
    i = min(int(x), len(seq) - 2)
    return [unit(add(mul(a, 1 - (x - i)), mul(b, x - i))) for a, b in zip(seq[i], seq[i + 1])]


def render(body, state, cam_yaw):
    """Dựng tấn bằng gv.render, rồi thay tay và chân đá theo quỹ đạo mẫu."""
    out = gv.render(body, state, cam_yaw, noise=0.0)
    w = {i: out[i]["world"] for i in range(33)}
    yaw = state["hip_yaw"] + cam_yaw
    dirs = state["arm"]
    for a, b in ARM_BONES:
        length = math.dist(body.upper[a], body.upper[b])
        w[b] = add(w[a], mul(world(unit(dirs[(a, b)]), yaw), length))
    if state.get("kick"):
        side, (thigh, shin, _), weight = state["kick"]
        k = 0 if side == "L" else 1
        hip, knee, ankle, heel, toe = 23 + k, 25 + k, 27 + k, 29 + k, 31 + k
        d1 = unit(add(mul(unit(sub(w[knee], w[hip])), 1 - weight), mul(world(thigh, yaw), weight)))
        d2 = unit(add(mul(unit(sub(w[ankle], w[knee])), 1 - weight), mul(world(shin, yaw), weight)))
        old_shin = unit(sub(w[ankle], w[knee]))
        old = {n: sub(w[n], w[ankle]) for n in (heel, toe)}
        w[knee] = add(w[hip], mul(d1, body.thigh))
        w[ankle] = add(w[knee], mul(d2, body.shank))
        for n in (heel, toe):  # bàn chân xoay cứng theo cẳng chân nên giữ nguyên kích thước
            w[n] = add(w[ankle], pitch(old[n], old_shin, d2, yaw))
    near = gv.CAM_DIST / (gv.CAM_DIST + state["feet"]["L"][0][2])
    for i in range(33):
        moved = sub(w[i], out[i]["world"])
        out[i]["img"] = [out[i]["img"][0] + body.kx * moved[0] * near, out[i]["img"][1] + body.ky * moved[1] * near,
                         body.kx * (w[i][2])]
        out[i]["world"] = [v + random.gauss(0, 0.00025) for v in w[i]]
    return out


def perform(body, n, cam_yaw, clips, source):
    vid = f"GEN_TG1F_{n:02d}"
    frames, poses = [], {}
    L = body.foot_len
    rest = 1.5 * L
    yaw0 = 0.0
    ready = {(a, b): unit(local(sub(body.upper[b], body.upper[a]), 0.0)) for a, b in ARM_BONES}
    state = dict(feet={"L": (mul(left(0), rest / 2), 0.0), "R": (mul(left(0), -rest / 2), 0.0)},
                 lift={"L": 0.0, "R": 0.0}, hip_yaw=yaw0, arm=dict(ready), kick=None, shift=None)
    now = dict(stance=("NARANHI_SEOGI", "NONE", "EXECUTING", "S001"), arm=("NONE", "NONE", "NONE", ""),
               kick=("NONE", "NONE", "NONE", ""))
    count = dict(stance=1, arm=0, kick=0)

    def emit():
        i = len(frames)
        fid = f"{vid}_{i:06d}"
        poses[fid] = render(body, state, cam_yaw)
        row = dict(frame_id=fid, video_id=vid, sequence_id=f"SEQ_{vid}", subject_id=body.subject,
                   frame_index=i, timestamp_ms=round(i * 1000 / 30, 3), pose_detected="true")
        for g in ("stance", "arm", "kick"):
            row.update(zip((f"{g}_label", f"{g}_side", f"{g}_phase", f"{g}_event_id"), now[g]))
        row["source_video_ids"] = source
        frames.append(row)

    def begin(group, label, side):
        count[group] += 1
        event = f"{group[0].upper()}{count[group]:03d}"
        now[group] = (label, side, "START", event)

    def idle(group):
        now[group] = ("NONE", "NONE", "NONE", "")

    def arm_frame(clip, t, start):
        seq, phases, _ = clip
        blend = ease(min(t * 3, 1.0))  # nối mượt từ tư thế tay trước đó
        target = at(seq, t)
        goal = {b: unit(add(mul(start[b], 1 - blend), mul(target[b], blend))) for b in ARM_BONES}
        state["arm"] = {b: unit(add(mul(state["arm"][b], 0.5), mul(goal[b], 0.5))) for b in ARM_BONES}  # làm mượt
        phase = at(phases, t)
        now["arm"] = (now["arm"][0], now["arm"][1], phase, now["arm"][3])

    def foot_path(mover, position, foot_yaw, pivot_yaw, hip_yaw, turn):
        """Trả về hàm đặt chân tại thời điểm t của một bước; chân trụ chỉ xoay."""
        pivot = "R" if mover == "L" else "L"
        start, p_yaw, h_yaw = state["feet"][mover], state["feet"][pivot][1], state["hip_yaw"]
        base = state["feet"][pivot][0]
        a, b = sub(start[0], base), sub(position, base)
        ya = io.yaw_of(a)
        sweep = io.wrap(io.yaw_of(b) - ya)
        if turn > 0:
            sweep = (io.yaw_of(b) - ya) % 360
        elif turn < 0:
            sweep = -((ya - io.yaw_of(b)) % 360)

        def angle(x, y, e):
            d = (y - x) % 360 if turn > 0 else -((x - y) % 360) if turn < 0 else io.wrap(y - x)
            if abs(d) > 270:  # đã gần đúng hướng, không quay cả vòng
                d = io.wrap(y - x)
            return x + d * e

        def place(t):
            e = ease(t)
            if turn:
                radius = mix(math.hypot(a[0], a[2]), math.hypot(b[0], b[2]), e) * (1 - 0.35 * math.sin(math.pi * e))
                pos = add(base, mul(fwd(ya + sweep * e), radius))
            else:
                pos = add(start[0], mul(sub(position, start[0]), e))
            state["feet"][mover] = (pos, angle(start[1], foot_yaw, e))
            state["feet"][pivot] = (base, angle(p_yaw, pivot_yaw, e))
            state["hip_yaw"] = angle(h_yaw, hip_yaw, e)
            state["lift"][mover] = 0.05 * body.leg * math.sin(math.pi * t)

        return place

    def centre_for(stance, front):
        """Vị trí hông và độ cao trong tấn."""
        if stance != "AP_KUBI":
            return None
        rear = "R" if front == "L" else "L"
        f, r = state["feet"][front][0], state["feet"][rear][0]
        height = 0.87 * body.leg
        back = math.sqrt((0.995 * body.leg) ** 2 - height**2)  # chân sau duỗi thẳng
        d = math.dist(f, r)
        return (add(r, mul(sub(f, r), min(back / d, 0.85))), height)

    speed = random.uniform(0.75, 1.3)
    for _ in range(random.randint(30, 45)):
        emit()
    front = "L"
    for mover, heading, turn, stance, tech, side, kick in FORM:
        clip = random.choice(clips[(tech, side)])
        stepped = mover is not None
        if stepped:
            front = mover
            s = 1 if front == "L" else -1
            pivot = "R" if front == "L" else "L"
            deep = stance == "AP_KUBI"
            length = L * random.uniform(*((3.3, 3.7) if deep else (1.85, 2.15)))
            width = L * random.uniform(*((0.9, 1.3) if deep else (0.35, 0.65)))
            target = add(state["feet"][pivot][0], add(mul(fwd(heading), length), mul(left(heading), s * width)))
            hips = heading - s * random.uniform(0 if deep else 10, 12 if deep else 30)
            args = (target, heading, heading - s * random.uniform(25, 33), hips, turn)

        if kick:
            # đá bằng chân sau theo quỹ đạo thật, rồi đặt xuống phía trước
            idle("stance")
            ksword = "LEFT" if kick == "L" else "RIGHT"
            kseq, kphases, _ = random.choice(clips[("AP_CHAGI", ksword)])
            begin("kick", "AP_CHAGI", ksword)
            total = max(40, int(len(kseq) * random.uniform(0.85, 1.15)))
            for j in range(total):
                t = (j + 1) / total
                state["kick"] = (kick, between(kseq, t), ease(min(t * 3, 1.0)))
                state["shift"] = None
                now["kick"] = ("AP_CHAGI", ksword, at(kphases, t), now["kick"][3])
                emit()
            idle("kick")

        duration = max(14, int(random.randint(18, 26) * speed * (1.5 if turn else 1.0)))
        place = foot_path(mover, *args) if stepped else None
        old_shift = state["shift"]
        idle("stance") if stepped else None
        begin("arm", tech, side)
        start_arm = dict(state["arm"])
        kick_pose = state["kick"]
        goal = None
        if stepped:  # tính trước vị trí hông ở cuối bước
            saved = (dict(state["feet"]), state["hip_yaw"], dict(state["lift"]))
            place(1.0)
            goal = centre_for(stance, front)
            flat = (mul(add(state["feet"]["L"][0], state["feet"]["R"][0]), 0.5), None)
            state["feet"], state["hip_yaw"], state["lift"] = saved
        for j in range(duration):
            t = (j + 1) / duration
            if stepped:
                place(t)
                mid = mul(add(state["feet"]["L"][0], state["feet"]["R"][0]), 0.5)
                c0, h0 = old_shift or (mid, body.floor)
                c1, h1 = goal or (mid, body.floor)
                e = ease(t)
                state["shift"] = None if not (old_shift or goal) else (
                    add(mul(c0 if old_shift else mid, 1 - e), mul(c1, e)), mix(h0, h1, e))
            if kick_pose:  # hạ chân đá về tư thế tấn
                state["kick"] = (kick_pose[0], kick_pose[1], 1 - ease(t))
            arm_frame(clip, t, start_arm)
            emit()
        state["kick"] = None
        state["lift"] = {"L": 0.0, "R": 0.0}
        if stepped:
            count["stance"] += 1
            now["stance"] = (stance, "LEFT" if front == "L" else "RIGHT", "EXECUTING", f"S{count['stance']:03d}")
        for j in range(int(random.randint(14, 30) * speed)):
            now["arm"] = (tech, side, "END", now["arm"][3])
            if j >= 8:
                now["stance"] = (*now["stance"][:2], "END", now["stance"][3])
            emit()
        idle("arm")

    # baro: xoay trái về hướng ban đầu
    place = foot_path("L", add(state["feet"]["R"][0], mul(left(0), rest)), 0.0, 0.0, 0.0, 1)
    idle("stance")
    old_shift, start_arm = state["shift"], dict(state["arm"])
    for j in range(30):
        t = (j + 1) / 30
        place(t)
        if old_shift:
            mid = mul(add(state["feet"]["L"][0], state["feet"]["R"][0]), 0.5)
            state["shift"] = (add(mul(old_shift[0], 1 - ease(t)), mul(mid, ease(t))), mix(old_shift[1], body.floor, ease(t)))
        state["arm"] = {b: add(mul(start_arm[b], 1 - ease(t)), mul(ready[b], ease(t))) for b in ARM_BONES}
        emit()
    state["shift"] = None
    begin("stance", "NARANHI_SEOGI", "NONE")
    now["stance"] = ("NARANHI_SEOGI", "NONE", "EXECUTING", now["stance"][3])
    for _ in range(30):
        emit()
    return frames, poses


def main(stances, real, root):
    random.seed(11)
    frames, poses = io.read(stances)
    ready = [f for f in frames if f["stance_label"] == "NARANHI_SEOGI" and f["frame_id"] in poses]
    base = poses[ready[len(ready) // 2]["frame_id"]]
    clips = load_clips(real)
    for key in sorted(clips):
        print(key, len(clips[key]), "đoạn mẫu")
    videos = sorted({c[2] for v in clips.values() for c in v})
    source = ";".join([frames[0]["video_id"], *videos])

    out_f, out_p = [], {}
    for n in range(1, 25):
        cam_yaw = random.choice([0] * 7 + [45, -45, 90, -90, 180]) + random.uniform(-8, 8)
        f, p = perform(gv.make_body(base, n), n, cam_yaw, clips, source)
        out_f += f
        out_p.update(p)
    root = Path(root)
    gv.save(root, "gen-taegeuk1-full", out_f, out_p)
    # cùng dữ liệu, mã tay theo web (Dataset Vault không nhận DAM, DO_HA...)
    vault = [dict(f, arm_label=VAULT_ARM.get(f["arm_label"], f["arm_label"])) for f in out_f]
    gv.save(root, "gen-taegeuk1-full-vault", vault, out_p)


if __name__ == "__main__":
    main(*sys.argv[1:4])
