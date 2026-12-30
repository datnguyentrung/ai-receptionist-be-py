"""Sinh đủ mẫu JUCHUM_SEOGI và YOP_SEOGI: nhiều vóc dáng, nhiều kiểu vào tấn, tay ngẫu nhiên.

python gen_stances.py <bộ gộp 11 bộ thật> <thư mục datasets>
"""

import math
import random
import sys
from pathlib import Path

import gen_taegeuk1 as tg
import gen_varied as gv
import pose_io as io

add, sub, mul, mix, ease, unit = tg.add, tg.sub, tg.mul, tg.mix, tg.ease, tg.unit
fwd, left = gv.fwd, gv.left


def toward(now, goal, limit=0.3):
    """Xoay hướng xương now về goal, tối đa limit radian mỗi frame để khớp không nhảy."""
    angle = math.acos(max(-1.0, min(1.0, tg.dot(now, goal))))
    k = min(1.0, limit / angle) if angle else 1.0
    return unit(add(mul(now, 1 - k), mul(goal, k)))


def shape(body, label, side, h):
    """Đích của một tấn: (chân trái, chân phải, hướng hông, độ cao hông); chân = (vị trí sàn, hướng)."""
    L = body.foot_len
    s = 1 if side == "LEFT" else -1
    height, hips = body.floor, h
    if label == "BEOM_SEOGI":  # chân sau 30°, 90% trọng lượng; chân trước chạm đất bằng mũi, gót nhấc
        a, b = ("L", "R") if s > 0 else ("R", "L")
        front = add(mul(fwd(h), L * random.uniform(0.45, 0.55)), mul(left(h), s * L * random.uniform(0.0, 0.2)))
        rear = mul(front, -1)
        feet = {a: (front, h), b: (rear, h - s * random.uniform(25, 33))}
        height = body.leg * (1 - random.uniform(0.12, 0.2))
        centre = add(rear, mul(sub(front, rear), 0.1))
        heel = {a: L * random.uniform(0.22, 0.38), b: 0.0}
        return feet, h - s * random.uniform(15, 30), height, centre, heel
    if label == "JUCHUM_SEOGI":
        half = L * random.uniform(1.18, 1.32)  # cổ chân -> cổ chân = 2,5 bàn chân
        feet = {"L": (mul(left(h), half), h), "R": (mul(left(h), -half), h)}
        height = body.leg * (1 - random.uniform(0.16, 0.28))
    elif label == "AP_SEOGI":
        front = add(mul(fwd(h), L * random.uniform(0.92, 1.08)), mul(left(h), s * L * 0.25))
        a, b = ("L", "R") if s > 0 else ("R", "L")
        feet = {a: (front, h), b: (mul(front, -1), h - s * random.uniform(25, 33))}
        hips = h - s * random.uniform(10, 30)
    else:  # NARANHI, và YOP = xoay một bàn chân 90° trên gót từ tấn song song
        half = L * random.uniform(0.65, 0.9)
        feet = {"L": (mul(left(h), half), h), "R": (mul(left(h), -half), h)}
        if label == "YOP_SEOGI":
            k = "L" if s > 0 else "R"
            turned = h + s * random.uniform(84, 96)
            back = abs(body.foot[k][0][2])  # khoảng cách ngang cổ chân -> gót
            heel = sub(feet[k][0], mul(fwd(h), back))
            feet[k] = (add(heel, mul(fwd(turned), back)), turned)
            hips = h + s * random.uniform(0, 20)
    centre = mul(add(feet["L"][0], feet["R"][0]), 0.5)
    return feet, hips, height, centre, {"L": 0.0, "R": 0.0}


def render(body, state, cam_yaw):
    """tg.render rồi nghiêng bàn chân nhấc gót quanh cổ chân (mũi vẫn chạm sàn, không đổi kích thước)."""
    out = tg.render(body, state, cam_yaw)
    for k, ankle, heel, toe in (("L", 27, 29, 31), ("R", 28, 30, 32)):
        raise_by = state["lift"][k + "heel"]
        if raise_by <= 0:
            continue
        a = out[ankle]["world"]
        flat = sub(out[toe]["world"], out[heel]["world"])
        f = unit([flat[0], 0.0, flat[2]])
        old = {i: sub(out[i]["world"], a) for i in (heel, toe)}
        along, down = tg.dot(old[toe], f), old[toe][1]
        angle = 0.0
        while angle < 1.2 and down * math.cos(angle) + along * math.sin(angle) < down + raise_by:
            angle += 0.005
        c, sn = math.cos(angle), math.sin(angle)
        for i, v in old.items():
            x, y = tg.dot(v, f), v[1]
            side = sub(v, add(mul(f, x), [0.0, y, 0.0]))
            new = add(a, add(side, add(mul(f, x * c - y * sn), [0.0, y * c + x * sn, 0.0])))
            move = sub(new, out[i]["world"])
            out[i]["img"] = [out[i]["img"][0] + body.kx * move[0], out[i]["img"][1] + body.ky * move[1], out[i]["img"][2]]
            out[i]["world"] = new
    return out


def perform(body, n, cam_yaw, clips, source, plan_items=None, prefix="GEN_JY"):
    vid = f"{prefix}_{n:02d}"
    frames, poses = [], {}
    feet, hips, height, _, _ = shape(body, "NARANHI_SEOGI", "NONE", 0)
    ready = {(a, b): unit(tg.local(sub(body.upper[b], body.upper[a]), 0.0)) for a, b in tg.ARM_BONES}
    state = dict(feet=feet, lift={"L": 0.0, "R": 0.0, "Lheel": 0.0, "Rheel": 0.0}, hip_yaw=hips, arm=dict(ready), kick=None,
                 shift=([0.0, 0.0, 0.0], height))
    arm = ["NONE", "NONE", "NONE", ""]
    count = dict(stance=0, arm=0)

    def emit(stance=("NONE", "NONE", "NONE", "")):
        i = len(frames)
        fid = f"{vid}_{i:06d}"
        poses[fid] = render(body, state, cam_yaw)
        row = dict(frame_id=fid, video_id=vid, sequence_id=f"SEQ_{vid}", subject_id=body.subject,
                   frame_index=i, timestamp_ms=round(i * 1000 / 30, 3), pose_detected="true")
        for g, v in (("stance", stance), ("arm", arm), ("kick", ("NONE", "NONE", "NONE", ""))):
            row.update(zip((f"{g}_label", f"{g}_side", f"{g}_phase", f"{g}_event_id"), v))
        row["source_video_ids"] = source
        frames.append(row)

    for _ in range(random.randint(20, 35)):
        emit()

    # 5 juchum + 3 yop mỗi bên, xen tấn chuẩn bị / ap seogi để điểm xuất phát thay đổi
    plan = list(plan_items or [("JUCHUM_SEOGI", "NONE")] * 5 + [("YOP_SEOGI", "LEFT"), ("YOP_SEOGI", "RIGHT")] * 3)
    random.shuffle(plan)
    full = []
    for item in plan:
        if random.random() < 0.35 or (full and full[-1] == item):
            full.append(random.choice([("NARANHI_SEOGI", "NONE"), ("AP_SEOGI", "LEFT"), ("AP_SEOGI", "RIGHT")]))
        full.append(item)

    heading = 0.0
    speed = random.uniform(0.8, 1.25)
    for label, side in full:
        if random.random() < 0.25:
            heading = random.choice([-90, -45, 0, 45, 90])
        target, t_hips, t_height, t_centre, t_heel = shape(body, label, side, heading)
        s_centre = state["shift"][0]
        s_heel = {k: state["lift"][k + "heel"] for k in "LR"}
        start = dict(state["feet"])
        s_hips, s_height, s_arm = state["hip_yaw"], state["shift"][1], dict(state["arm"])
        clip = None
        if random.random() < 0.5:  # tay độc lập với tấn
            tech, hand = random.choice(sorted(clips.keys() - {("AP_CHAGI", "LEFT"), ("AP_CHAGI", "RIGHT")}))
            clip = random.choice(clips[(tech, hand)])
            count["arm"] += 1
            arm[:] = [tech, hand, "START", f"A{count['arm']:03d}"]
        else:
            arm[:] = ["NONE", "NONE", "NONE", ""]
        moves = {k: math.dist(start[k][0], target[k][0]) for k in "LR"}
        frames_count = max(14, int(random.randint(18, 28) * speed))
        for j in range(frames_count):
            t = (j + 1) / frames_count
            e = ease(t)
            for k in "LR":
                pos = add(mul(start[k][0], 1 - e), mul(target[k][0], e))
                state["feet"][k] = (pos, start[k][1] + io.wrap(target[k][1] - start[k][1]) * e)
                state["lift"][k] = 0.0
                state["lift"][k + "heel"] = mix(s_heel[k], t_heel[k], e)
                if moves[k] > 0.6 * body.foot_len and moves[k] == max(moves.values()):
                    state["lift"][k] = 0.05 * body.leg * math.sin(math.pi * t)
                state["lift"][k] += state["lift"][k + "heel"]  # gót nhấc thì cổ chân cao lên tương ứng
            state["hip_yaw"] = s_hips + io.wrap(t_hips - s_hips) * e
            state["shift"] = (add(mul(s_centre, 1 - e), mul(t_centre, e)), mix(s_height, t_height, e))
            if clip:
                seq, phases, _ = clip
                blend = ease(min(t * 2.5, 1.0))
                state["arm"] = {b: toward(state["arm"][b], unit(add(mul(s_arm[b], 1 - blend), mul(tg.at(seq, t)[b], blend)))) for b in tg.ARM_BONES}
                arm[2] = tg.at(phases, t)
            else:
                state["arm"] = {b: toward(state["arm"][b], unit(add(mul(s_arm[b], 1 - e), mul(ready[b], e)))) for b in tg.ARM_BONES}
            emit()
        count["stance"] += 1
        event = f"S{count['stance']:03d}"
        if clip:
            arm[2] = "END"
        for j in range(int(random.randint(24, 55) * speed)):
            if clip:  # tay đi nốt tới tư thế cuối
                state["arm"] = {b: toward(state["arm"][b], clip[0][-1][b]) for b in tg.ARM_BONES}
            emit((label, side, "EXECUTING" if j < 8 else "END", event))
    arm[:] = ["NONE", "NONE", "NONE", ""]
    for _ in range(20):
        emit()
    return frames, poses


def main(real, root):
    random.seed(23)
    frames, poses = io.read(real)
    ready = [f for f in frames if f["stance_label"] == "NARANHI_SEOGI" and f["video_id"] not in tg.HELD_OUT and f["frame_id"] in poses]
    base = poses[ready[len(ready) // 2]["frame_id"]]
    clips = tg.load_clips(real)
    videos = sorted({c[2] for v in clips.values() for c in v})
    source = ";".join(sorted({ready[len(ready) // 2]["video_id"], *videos}))
    out_f, out_p = [], {}
    for n in range(1, 45):
        cam_yaw = random.choice([0] * 4 + [45, -45, 90, -90, 135, -135, 180]) + random.uniform(-10, 10)
        f, p = perform(gv.make_body(base, n), n, cam_yaw, clips, source)
        out_f += f
        out_p.update(p)
    gv.save(Path(root), "gen-juchum-yop", out_f, out_p)


if __name__ == "__main__":
    main(*sys.argv[1:3])
