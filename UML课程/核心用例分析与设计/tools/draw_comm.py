# -*- coding: utf-8 -*-
"""通信图（两张）：对象协作骨架。

画法：
- 对象框 + 链；链上按顺序分段画小箭头，序号沿段递增
- 实线箭头＝调用，虚线箭头＝返回，红色虚线＝异常，回折箭头＝自消息
- 标签放在箭头中点、沿链法线偏移，并按序号左右交替，避免同链标签叠在一起

为避免"一页放不下"，通信图只画**主流程的调用与关键返回**；
完整消息序列（含每条异常分支）见顺序图，两者的对象与链一一对应。
"""
from __future__ import annotations

import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Circle, FancyBboxPatch

for cand in ["Microsoft YaHei", "SimHei", "SimSun"]:
    try:
        fm.findfont(fm.FontProperties(family=cand), fallback_to_default=False)
        plt.rcParams["font.sans-serif"] = [cand]
        break
    except Exception:
        continue
plt.rcParams["axes.unicode_minus"] = False

OUT = Path(__file__).resolve().parents[1] / "diagrams"
INK = "#1F2937"
LINK = "#94A3B8"
CALL = "#2C3E50"
RET = "#5D6D7E"
ERR = "#B03A2E"
BOX_FC = "#F7F9FC"
BOX_W, BOX_H = 2.10, 0.56


def canvas(w_in, h_in, xlim, ylim):
    fig = plt.figure(figsize=(w_in, h_in), dpi=220)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.set_xlim(*xlim)
    ax.set_ylim(*ylim)
    return fig, ax


def obj(ax, x, y, name, stereo=None, fs=10.2):
    ax.add_patch(FancyBboxPatch((x - BOX_W / 2, y - BOX_H / 2), BOX_W, BOX_H,
                                boxstyle="round,pad=0.06,rounding_size=0.12",
                                facecolor=BOX_FC, edgecolor=INK, lw=1.2, zorder=5))
    if stereo:
        ax.text(x, y + 0.13, stereo, ha="center", va="center", fontsize=7.4,
                color="#5B6573", style="italic", zorder=6)
        ax.text(x, y - 0.13, name, ha="center", va="center", fontsize=fs, color=INK, zorder=6)
    else:
        ax.text(x, y, name, ha="center", va="center", fontsize=fs, color=INK, zorder=6)


def actor(ax, x, y, label, fs=10.2):
    ax.add_patch(Circle((x, y + 0.42), 0.19, fill=False, ec="#C87F0A", lw=1.3, zorder=5))
    ax.add_line(Line2D([x, x], [y + 0.23, y - 0.16], color="#C87F0A", lw=1.3, zorder=5))
    ax.add_line(Line2D([x - 0.30, x + 0.30], [y + 0.06, y + 0.06], color="#C87F0A", lw=1.3, zorder=5))
    ax.add_line(Line2D([x - 0.24, x, x + 0.24], [y - 0.44, y - 0.16, y - 0.44],
                       color="#C87F0A", lw=1.3, zorder=5))
    ax.text(x, y - 0.62, label, ha="center", va="top", fontsize=fs, color=INK)


def chain(ax, p1, p2):
    ax.add_line(Line2D([p1[0], p2[0]], [p1[1], p2[1]], color=LINK, lw=1.0, zorder=1))


def messages(ax, pa, pb, msgs, fs=8.5, base_off=0.26):
    """msgs: [(num, label, 'a2b'|'b2a', 'call'|'ret'|'err')]，沿链 pa→pb 依次排布。"""
    n = len(msgs)
    dx, dy = pb[0] - pa[0], pb[1] - pa[1]
    length = math.hypot(dx, dy)
    nx, ny = -dy / length, dx / length          # 法线
    # 距两端至少留出 0.95 单位：否则首/末段的消息标签会压到对象框上
    pad = min(0.36, 1.20 / length) if length else 0.0
    for i, (num, label, direction, kind) in enumerate(msgs):
        span = 1.0 - 2 * pad
        t0 = pad + span * (i + 0.18) / n
        t1 = pad + span * (i + 0.82) / n
        if direction == "b2a":
            t0, t1 = t1, t0
        p0 = (pa[0] + dx * t0, pa[1] + dy * t0)
        p1 = (pa[0] + dx * t1, pa[1] + dy * t1)
        color = ERR if kind == "err" else (RET if kind == "ret" else CALL)
        style = (0, (4, 2.5)) if kind in ("ret", "err") else "solid"
        ax.annotate("", xy=p1, xytext=p0, zorder=4,
                    arrowprops=dict(arrowstyle="-|>", color=color, lw=1.1,
                                    linestyle=style, shrinkA=0, shrinkB=0,
                                    mutation_scale=9))
        mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
        # 同一条链上的标签左右交替并随序号外推，避免叠成一团
        # 按序号左右交替即可：段位置已把正/反向消息分开，再按方向翻转会抵消交替
        side = 1 if i % 2 == 0 else -1
        horiz = abs(dy) < abs(dx)          # 水平链的标签要上下让开
        off = base_off * (1.7 if horiz else 1.0) + 0.09 * (i // 2)
        ax.text(mx + nx * off * side, my + ny * off * side, f"{num}. {label}",
                ha="center", va="center", fontsize=fs, color=color, zorder=7, linespacing=1.35,
                bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.88))


def selfmsg(ax, p, num, label, dx=0.0, dy=None, side="right", fs=8.4):
    """自消息：从框边出发折回，箭头平行于框边。dy>0 向上，<0 向下。"""
    x, y = p
    up = (dy or 1) > 0
    y_edge = y + BOX_H / 2 + 0.05 if up else y - BOX_H / 2 - 0.05
    x0 = x + dx
    x1 = x0 + (0.52 if side == "right" else -0.52)
    y1 = y_edge + (0.30 if up else -0.30)
    ax.add_line(Line2D([x0, x0], [y_edge, y1], color=CALL, lw=1.0, zorder=4))
    ax.add_line(Line2D([x0, x1], [y1, y1], color=CALL, lw=1.0, zorder=4))
    ax.annotate("", xy=(x1, y1), xytext=(x1 + (-0.001 if side == "right" else 0.001), y1),
                arrowprops=dict(arrowstyle="-|>", color=CALL, lw=1.0, shrinkA=0, shrinkB=0,
                                mutation_scale=8), zorder=4)
    tx = x1 + (0.06 if side == "right" else -0.06)
    ax.text(tx, y1, f"{num}. {label}", ha="left" if side == "right" else "right",
            va="center", fontsize=fs, color=CALL, zorder=7)


def save(fig, name):
    path = OUT / name
    fig.savefig(path, dpi=220, facecolor="white")
    plt.close(fig)
    from PIL import Image
    im = Image.open(path)
    print(f"saved {name:16s} {im.size[0]}x{im.size[1]} px = "
          f"{im.size[0] / 220 * 2.54:.1f}x{im.size[1] / 220 * 2.54:.1f} cm")


# ---------------------------------------------------------------- 通信图一
def build_comm_l2():
    fig, ax = canvas(9.4, 6.9, (-9.8, 8.4), (-5.8, 5.6))
    U, EP = (-8.8, 0.2), (-4.9, 0.2)
    ORC = (0.0, 0.2)
    CRE, GW = (-3.4, -3.5), (0.0, 4.6)
    XRE, LRE, PUSH = (5.4, 0.2), (3.6, -3.5), (0.0, -4.4)

    actor(ax, *U, "学习者")
    obj(ax, *EP, ":L2Endpoint", "«boundary»")
    obj(ax, *ORC, ":L2Orchestrator", "«control»")
    obj(ax, *CRE, ":主张仓储")
    obj(ax, *GW, ":模型网关", "«gateway»")
    obj(ax, *XRE, ":冲突仓储")
    obj(ax, *LRE, ":判定日志仓储")
    obj(ax, *PUSH, ":推送服务", "«service»")

    for a, b in [(U, EP), (EP, ORC), (ORC, CRE), (ORC, GW), (ORC, XRE), (ORC, LRE), (ORC, PUSH)]:
        chain(ax, a, b)

    messages(ax, U, EP, [(1, "POST /l2/scan", "a2b", "call")])
    messages(ax, EP, ORC, [(2, "scan(userId)", "a2b", "call")])
    messages(ax, ORC, CRE, [(3, "listActive", "a2b", "call"), (4, ":OK(条目与主张)", "b2a", "ret"),
                            (7, "替换主张＋写向量", "a2b", "call")])
    messages(ax, ORC, GW, [(5, "chat(提取主张)", "a2b", "call"), (6, ":OK(claims)", "b2a", "ret"),
                           (8, "chat(冲突判定)", "a2b", "call"), (9, ":OK(judgment)", "b2a", "ret"),
                           (12, "chat(复核)", "a2b", "call"), (13, ":OK(review)", "b2a", "ret")])
    messages(ax, ORC, XRE, [(11, "upsert / retract", "a2b", "call")])
    messages(ax, ORC, LRE, [(10, "create(判定行)", "a2b", "call"),
                            (14, "create(复核行)", "a2b", "call")])
    messages(ax, ORC, PUSH, [(15, "enqueue(conflict)", "a2b", "call")])

    ax.text(0, -5.55,
            "编号为通信图自身的消息顺序；完整序列（含异常分支、自消息与全部返回）见顺序图 5-1。",
            ha="center", fontsize=8.2, color="#6B7280")
    save(fig, "comm_l2.png")


def build_comm_chat():
    fig, ax = canvas(9.4, 6.9, (-9.8, 8.4), (-5.8, 5.6))
    U, EP = (-8.8, 1.2), (-5.0, 1.2)
    CP, RT = (0.0, 0.4), (0.0, 4.4)
    GW, REPO = (5.4, 4.0), (5.4, 0.4)
    TS, WK = (0.0, -3.4), (-4.9, -4.1)

    actor(ax, *U, "学习者")
    obj(ax, *EP, ":AgentEndpoint", "«boundary»")
    obj(ax, *CP, ":Copilot", "«control»")
    obj(ax, *RT, ":意图路由", "«control»")
    obj(ax, *GW, ":模型网关", "«gateway»")
    obj(ax, *REPO, ":会话仓储")
    obj(ax, *TS, ":TurnService", "«utility»")
    obj(ax, *WK, ":后台 Worker", "«service»")

    for a, b in [(U, EP), (EP, CP), (CP, RT), (CP, REPO), (CP, TS), (RT, GW), (TS, REPO),
                 (TS, WK), (TS, GW)]:
        chain(ax, a, b)

    messages(ax, U, EP, [(1, "POST /agent/chat", "a2b", "call")])
    messages(ax, EP, CP, [(2, "handle()", "a2b", "call")])
    messages(ax, CP, RT, [(5, "route()", "a2b", "call"),
                          (8, ":OK(CapabilityRoute)", "b2a", "ret")])
    messages(ax, CP, REPO, [(3, "loadOrCreate", "a2b", "call"), (4, ":OK", "b2a", "ret")])
    messages(ax, CP, TS, [(9, "startTurn()", "a2b", "call")])
    messages(ax, RT, GW, [(6, "chat(路由)", "a2b", "call"), (7, ":OK", "b2a", "ret")])
    messages(ax, TS, REPO, [(10, "追加待落地卡", "a2b", "call"), (15, "finishTurn()", "a2b", "call")])
    messages(ax, TS, WK, [(11, "enqueue+nudge", "a2b", "call"),
                          (12, "executeCapability", "b2a", "call")])
    messages(ax, TS, GW, [(13, "执行能力", "a2b", "call"), (14, ":OK(结果)", "b2a", "ret")])

    ax.text(0, -5.55,
            "编号为通信图自身的消息顺序；同步能力路径（TurnService.executeCapability 直接执行）与"
            "异常分支见顺序图 5-2。",
            ha="center", fontsize=8.2, color="#6B7280")
    save(fig, "comm_chat.png")


if __name__ == "__main__":
    build_comm_l2()
    build_comm_chat()
