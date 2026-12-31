"""Bản tham chiếu CHÉP NGUYÊN từ notebook train (cell 8 và 12). Không sửa tay; chỉ dùng để test parity."""
# ruff: noqa
# fmt: off
import math
import random

import numpy as np

GROUPS = ["stance", "arm", "kick"]
SIDES = ["NONE", "LEFT", "RIGHT"]
CLASSES = {"stance": ["NONE", "MOA_SEOGI", "NARANHI_SEOGI", "AP_SEOGI", "JUCHUM_SEOGI", "AP_KUBI", "DWIT_KUBI", "YOP_SEOGI", "BEOM_SEOGI", "KHAC"], "arm": ["NONE", "DAM", "DO_HA", "DO_TRUNG", "DO_THUONG", "DO_1TAY", "DO_2TAY", "KHAC"], "kick": ["NONE", "AP_CHAGI", "DOLLYO_CHAGI", "YOP_CHAGI"]}

BODY = [0] + list(range(11, 33))
MIRROR = [0,4,5,6,1,2,3,8,7,10,9,12,11,14,13,16,15,18,17,20,19,22,21,24,23,26,25,28,27,30,29,32,31]

def ffill(a):
    """Điền frame thiếu bằng frame trước (causal)."""
    a = a.copy()
    ok = np.isfinite(a.reshape(len(a), -1)).all(1)
    idx = np.maximum.accumulate(np.where(ok, np.arange(len(a)), -1))
    out = a[np.maximum(idx, 0)]
    out[idx < 0] = 0
    return out

def norm(v): return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-6)
def angle(a, b, c): return np.arccos(np.clip((norm(a-b) * norm(c-b)).sum(-1), -1, 1)) / math.pi
def dist(a, b): return np.linalg.norm(a - b, axis=-1)

def features(pose, hands):
    vis = np.nan_to_num(pose[:, :, 3])
    J = ffill(pose[:, :, :3])
    J = J - (J[:, 23:24] + J[:, 24:25]) / 2
    leg = dist(J[:,23], J[:,25]) + dist(J[:,25], J[:,27]) + dist(J[:,24], J[:,26]) + dist(J[:,26], J[:,28])
    torso = dist((J[:,11]+J[:,12])/2, np.zeros(3))
    scale = float(np.median((leg/2 + torso)[:60])) or 1.0   # hiệu chỉnh từ 2 giây đầu
    # xoay quanh trục đứng để trục hông (phải -> trái) nằm trên +x
    yaw = np.arctan2(J[:,23,2] - J[:,24,2], J[:,23,0] - J[:,24,0])
    c, s = np.cos(yaw)[:, None], np.sin(yaw)[:, None]
    P = np.stack([c*J[:,:,0] + s*J[:,:,2], J[:,:,1], -s*J[:,:,0] + c*J[:,:,2]], -1) / scale
    B = P[:, BODY]
    vel = np.diff(B, axis=0, prepend=B[:1])
    dyaw = np.diff(yaw, prepend=yaw[:1])
    L = leg / 2 / scale
    foot = (dist(P[:,29], P[:,31]) + dist(P[:,30], P[:,32])) / 2 + 1e-3
    geo = [angle(P[:,23],P[:,25],P[:,27]), angle(P[:,24],P[:,26],P[:,28]),
           angle(P[:,11],P[:,13],P[:,15]), angle(P[:,12],P[:,14],P[:,16]),
           (np.maximum(P[:,27,1], P[:,28,1])) / (L + 1e-6),               # chiều cao hông / chân
           P[:,27,0]-P[:,28,0], P[:,27,2]-P[:,28,2], P[:,27,1]-P[:,28,1],
           dist(P[:,27], P[:,28]) / foot / 4,
           P[:,15,1]-P[:,11,1], P[:,16,1]-P[:,12,1], dist(P[:,15], P[:,16]),
           dist(P[:,15], (P[:,11]+P[:,12])/2), dist(P[:,16], (P[:,11]+P[:,12])/2),
           np.sin(yaw), np.cos(yaw), np.sin(dyaw)*5, np.cos(dyaw)]
    feet = [norm(P[:,31]-P[:,29]), norm(P[:,32]-P[:,30])]                  # hướng bàn chân so với hông
    H = []
    for k in range(2):
        h = hands[:, k]
        seen = np.isfinite(h).all((1, 2))
        h = np.nan_to_num(h - h[:, :1])
        h = h / (np.linalg.norm(h[:, 9:10], axis=-1, keepdims=True) + 1e-6)
        h = np.stack([c*h[:,:,0] + s*h[:,:,2], h[:,:,1], -s*h[:,:,0] + c*h[:,:,2]], -1)
        h[~seen] = 0
        H += [h.reshape(len(h), -1), seen[:, None]]
    n = len(J)
    X = np.concatenate([B.reshape(n, -1), vis[:, BODY], vel.reshape(n, -1)*10,
                        np.stack(geo, 1), *feet, *H], 1).astype(np.float32)
    return np.clip(np.nan_to_num(X), -5, 5)


def segments(lab, side, bnd, conf, g, min_len=6):
    key = lab * 3 + side
    cuts, last = [0], 0
    for t in range(1, len(key)):
        peak = bnd[t] > 0.5 and bnd[t] >= bnd[t-1] and t+1 < len(key) and bnd[t] >= bnd[t+1]
        if key[t] != key[t-1] or (peak and t - last >= 12):
            cuts.append(t); last = t
    cuts.append(len(key))
    return [(a, b, CLASSES[g][lab[a]], SIDES[side[a]], float(conf[a:b].mean()))
            for a, b in zip(cuts[:-1], cuts[1:]) if lab[a] and b - a >= min_len]
