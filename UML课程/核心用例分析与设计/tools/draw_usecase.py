# -*- coding: utf-8 -*-
"""用例图（两张）：UC-L2 冲突检测与裁定 / UC-CHAT 对话即入口。

为什么自绘而不是 PlantUML：用例图是「参与者 + 椭圆 + 少量虚线关系」，
PlantUML 的自动布局会把 extend/include 标签叠在一起、把参与者连线绕成长弧。
这里坐标写死，且**所有关系线走正交折线**（先横后竖 / 先竖后横），端点落在
椭圆边缘——与类图、包图的走线风格保持一致。

重新生成：python tools/draw_usecase.py
"""
from __future__ import annotations

import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Circle, Ellipse, FancyArrowPatch, Rectangle

for cand in ["Microsoft YaHei", "SimHei", "SimSun"]:
    try:
        fm.findfont(fm.FontProperties(family=cand), fallback_to_default=False)
        plt.rcParams["font.sans-serif"] = [cand]
        break
    except Exception:
        continue
plt.rcParams["axes.unicode_minus"] = False

OUT = Path(__file__).resolve().parents[1] / "diagrams"

INK = "#111827"
MUTED = "#6B7280"
ACTOR = "#C87F0A"
EXT_SYS = "#1F6FEB"
BOUND = "#475467"
LINE = "#8A94A6"
INC = "#2E5AAC"
EXT = "#B54708"
FILL = "#F4F7FB"
W, H = 31.0, 11.0          # 椭圆宽高（坐标单位）
DASH = (0, (5, 3))


def draw_actor(ax, x, y, label, edge=ACTOR, fs=8.8):
    ax.add_patch(Circle((x, y + 3.2), 1.6, fill=False, ec=edge, lw=1.4, zorder=5))
    ax.add_line(Line2D([x, x], [y + 1.6, y - 2.2], color=edge, lw=1.4, zorder=5))
    ax.add_line(Line2D([x - 2.6, x + 2.6], [y + 0.4, y + 0.4], color=edge, lw=1.4, zorder=5))
    ax.add_line(Line2D([x - 2.2, x, x + 2.2], [y - 5.4, y - 2.2, y - 5.4], color=edge, lw=1.4, zorder=5))
    ax.text(x, y - 7.2, label, ha="center", va="top", fontsize=fs, color=INK, linespacing=1.45)


def draw_usecase(ax, cx, cy, text, fs=8.6):
    ax.add_patch(Ellipse((cx, cy), W, H, facecolor=FILL, edgecolor=BOUND, lw=1.1, zorder=4))
    ax.text(cx, cy, text, ha="center", va="center", fontsize=fs, color=INK, linespacing=1.4, zorder=6)


def edge_point(cx, cy, tx, ty, gap=0.7):
    """椭圆（中心 cx,cy；尺寸 W,H）朝 (tx,ty) 方向的边缘点。"""
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    t = 1.0 / math.sqrt((dx / (W / 2)) ** 2 + (dy / (H / 2)) ** 2)
    k = 1.0 + gap / (math.hypot(dx, dy) * t)
    return cx + dx * t * k, cy + dy * t * k


def bus(ax, actor_xy, bus_x, targets, color=LINE):
    """参与者 → 若干用例：一条竖总线 + 若干横线（全正交）。"""
    ax_y = actor_xy[1]
    ax.add_line(Line2D([actor_xy[0], bus_x], [ax_y, ax_y], color=color, lw=1.0, zorder=2))
    ys = [t[1] for t in targets]
    ax.add_line(Line2D([bus_x, bus_x], [min(ys + [ax_y]), max(ys + [ax_y])],
                       color=color, lw=1.0, zorder=2))
    for cx, cy in targets:
        x_to = cx - W / 2 - 0.7 if cx > bus_x else cx + W / 2 + 0.7
        ax.add_line(Line2D([bus_x, x_to], [cy, cy], color=color, lw=1.0, zorder=2))


def dep(ax, src, dst, mode="hv", color=INC, label=None, lab=(0, 0),
        fs=7.2, ha="center", va="center"):
    """include / extend：正交折线 + 空心箭头（指向被依赖/基用例）。

    mode="hv"：先水平走到 dst 的 x，再垂直落到 dst（适合左右关系）；
    mode="vh"：先垂直走到 dst 的 y，再水平落到 dst（适合上下关系）。
    """
    corner = (dst[0], src[1]) if mode == "hv" else (src[0], dst[1])
    ax.add_line(Line2D([src[0], corner[0]], [src[1], corner[1]],
                       color=color, lw=1.0, ls=DASH, zorder=3))
    ax.add_patch(FancyArrowPatch(corner, dst, arrowstyle="-|>", mutation_scale=10, lw=1.0,
                                 linestyle=DASH, color=color, zorder=3,
                                 shrinkA=0, shrinkB=0))
    if label:
        mx, my = (src[0] + corner[0]) / 2 + lab[0], (src[1] + corner[1]) / 2 + lab[1]
        ax.text(mx, my, label, ha=ha, va=va, fontsize=fs, color=color,
                linespacing=1.5, zorder=7,
                bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="none", alpha=0.92))


def canvas(w_in, h_in, xlim, ylim):
    fig = plt.figure(figsize=(w_in, h_in), dpi=220)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.set_xlim(*xlim)
    ax.set_ylim(*ylim)
    return fig, ax


def save(fig, name):
    path = OUT / name
    fig.savefig(path, dpi=220, facecolor="white")
    plt.close(fig)
    from PIL import Image
    im = Image.open(path)
    print(f"saved {name:16s} {im.size[0]}x{im.size[1]} px = "
          f"{im.size[0] / 220 * 2.54:.1f}x{im.size[1] / 220 * 2.54:.1f} cm")


# ------------------------------------------------------------ 图一 UC-L2
def build_uc_l2():
    fig, ax = canvas(9.2, 5.9, (0, 208), (0, 128))
    ax.add_patch(Rectangle((26, 6), 160, 114, fill=False, ec=BOUND, lw=1.5, zorder=1))
    ax.text(106, 123, "认知副驾 —— 观点冲突检测与裁定（L2）", ha="center", va="bottom",
            fontsize=10.2, color=INK)

    U, LLM = (10, 64), (198, 92)
    draw_actor(ax, *U, "学习者")
    draw_actor(ax, *LLM, "判定模型服务\n（DeepSeek）\n«外部系统»", edge=EXT_SYS, fs=8.4)

    scan, review, handle, log = (58, 104), (58, 80), (58, 52), (58, 26)
    extract, judge, attribute, rejudge = (110, 104), (110, 80), (164, 80), (110, 40)

    draw_usecase(ax, *scan, "扫描并检测\n观点冲突")
    draw_usecase(ax, *review, "复核边界判定")
    draw_usecase(ax, *handle, "处置冲突\n（忽略 / 采纳）")
    draw_usecase(ax, *log, "记录反馈事件")
    draw_usecase(ax, *extract, "提取原子主张")
    draw_usecase(ax, *judge, "判定观点关系")
    draw_usecase(ax, *attribute, "请求冲突归因")
    draw_usecase(ax, *rejudge, "发起重判（翻案）")

    bus(ax, (U[0] + 2.8, U[1]), 20, [scan, handle, rejudge])
    bus(ax, (LLM[0] - 2.8, LLM[1]), 192, [extract, attribute], color=EXT_SYS)

    # include：基用例 → 被包含用例（全部正交）
    dep(ax, edge_point(*scan, *extract), edge_point(*extract, *scan),
        label="«include»", lab=(0, 1.6))
    dep(ax, edge_point(*scan, *judge), (judge[0], judge[1] + H / 2 + 0.7), mode="vh",
        label="«include»", lab=(-2.6, 6.2))
    dep(ax, edge_point(*review, *judge), edge_point(*judge, *review),
        label="«include»", lab=(0, 1.6))
    dep(ax, edge_point(*handle, *log), edge_point(*log, *handle),
        mode="vh", label="«include»", lab=(2.6, 0), ha="left")
    dep(ax, edge_point(*rejudge, *judge), (judge[0], judge[1] - H / 2 - 0.7), mode="vh",
        label="«include»", lab=(-2.6, -6.0))

    # extend：扩展用例 → 基用例
    dep(ax, edge_point(*review, *scan), edge_point(*scan, *review), mode="vh", color=EXT,
        label="«extend»\n置信度落入复核区间", lab=(15.6, 0), ha="left")
    dep(ax, edge_point(*attribute, *judge), edge_point(*judge, *attribute), color=EXT,
        label="«extend»\n用户点开「为什么会冲突」", lab=(0, -2.4), fs=7.0)

    ax.text(106, 1.6, "前提：知识条目已提取出主张，且存在同主题的主张对；"
                      "关联线一律正交走线，语义见正文用例规约",
            ha="center", va="bottom", fontsize=7.4, color=MUTED)
    save(fig, "uc1_l2.png")


# ------------------------------------------------------------ 图二 UC-CHAT
def build_uc_chat():
    fig, ax = canvas(9.2, 5.9, (0, 208), (0, 128))
    ax.add_patch(Rectangle((26, 6), 160, 114, fill=False, ec=BOUND, lw=1.5, zorder=1))
    ax.text(106, 123, "认知副驾 —— 对话即入口：一句话调用一项能力", ha="center", va="bottom",
            fontsize=10.2, color=INK)

    U, LLM = (10, 64), (198, 104)
    draw_actor(ax, *U, "学习者")
    draw_actor(ax, *LLM, "模型服务\n（DeepSeek）\n«外部系统»", edge=EXT_SYS, fs=8.4)

    start, action, poll = (58, 104), (58, 58), (58, 26)
    intent, dispatch, chat, async_run = (110, 104), (110, 80), (164, 80), (110, 52)

    draw_usecase(ax, *start, "发起一轮对话")
    draw_usecase(ax, *action, "提交卡片快操作")
    draw_usecase(ax, *poll, "轮询回合结果")
    draw_usecase(ax, *intent, "识别意图")
    draw_usecase(ax, *dispatch, "分发能力")
    draw_usecase(ax, *chat, "生成对话回复")
    draw_usecase(ax, *async_run, "异步执行耗时能力")

    bus(ax, (U[0] + 2.8, U[1]), 20, [start, action, poll])
    bus(ax, (LLM[0] - 2.8, LLM[1]), 192, [intent, chat], color=EXT_SYS)

    dep(ax, edge_point(*start, *intent), edge_point(*intent, *start),
        label="«include»", lab=(0, 1.6))
    dep(ax, edge_point(*start, *dispatch), (dispatch[0], dispatch[1] + H / 2 + 0.7), mode="vh",
        label="«include»", lab=(-2.6, 6.2))
    dep(ax, edge_point(*dispatch, *chat), edge_point(*chat, *dispatch),
        label="«include»\n能力 = chat", lab=(0, 1.8), fs=7.0)
    dep(ax, edge_point(*async_run, *dispatch), (dispatch[0], dispatch[1] - H / 2 - 0.7), mode="vh",
        color=EXT, label="«extend»\n能力属于耗时集合\n且 worker 已启用", lab=(-9.5, 0), ha="right", fs=7.0)

    ax.text(106, 1.6, "「轮询回合结果」是前端在异步回合未落地前的读取动作（每 1.5 s），不新增回合；"
                      "「提交卡片快操作」不做意图识别，按钮自带能力与参数",
            ha="center", va="bottom", fontsize=7.4, color=MUTED)
    save(fig, "uc2_chat.png")


if __name__ == "__main__":
    build_uc_l2()
    build_uc_chat()
