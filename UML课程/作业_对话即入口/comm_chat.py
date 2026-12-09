# -*- coding: utf-8 -*-
"""通信图：对话即入口 · 一轮提问（含异常分支）。
编号与 seq_chat.puml 严格一致（1–37）。
画法：链一条实线；消息是链上分段的小箭头（实线=调用，虚线=返回，红色=异常/回滚）。
"""
import math
from pathlib import Path

INK = "#111111"
ERR = "#B03A2E"
LINK = "#5D6D7E"
FONT = "'Arial','Microsoft YaHei',sans-serif"
W, H = 2400, 1660
SEG = 74        # 单条消息箭头长度
LABEL_OFF = 24  # 标签离链的距离


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text(x, y, s, fs=12.5, anchor="middle", fill=INK):
    style = "paint-order:stroke;stroke:#ffffff;stroke-width:5;stroke-linejoin:round;stroke-linecap:round"
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{fs}" fill="{fill}" '
            f'text-anchor="{anchor}" style="{style}">{esc(s)}</text>')


def box(x, y, w, h, name, stereo=None):
    s = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#ffffff" stroke="{INK}" stroke-width="1.5"/>']
    cy = y + h / 2
    if stereo:
        s.append(text(x + w / 2, cy - 9, stereo, 12))
        s.append(f'<text x="{x + w / 2}" y="{cy + 11}" font-family="{FONT}" font-size="17" fill="{INK}" '
                 f'text-anchor="middle" text-decoration="underline">{esc(name)}</text>')
    else:
        s.append(f'<text x="{x + w / 2}" y="{cy + 6}" font-family="{FONT}" font-size="17" fill="{INK}" '
                 f'text-anchor="middle" text-decoration="underline">{esc(name)}</text>')
    return "".join(s)


def actor(cx, cy, label):
    s = [f'<circle cx="{cx}" cy="{cy}" r="13" fill="#ffffff" stroke="{INK}" stroke-width="1.5"/>']
    top = cy + 13
    s.append(f'<line x1="{cx}" y1="{top}" x2="{cx}" y2="{top + 38}" stroke="{INK}" stroke-width="1.5"/>')
    s.append(f'<line x1="{cx - 22}" y1="{top + 15}" x2="{cx + 22}" y2="{top + 15}" stroke="{INK}" stroke-width="1.5"/>')
    s.append(f'<line x1="{cx}" y1="{top + 38}" x2="{cx - 18}" y2="{top + 68}" stroke="{INK}" stroke-width="1.5"/>')
    s.append(f'<line x1="{cx}" y1="{top + 38}" x2="{cx + 18}" y2="{top + 68}" stroke="{INK}" stroke-width="1.5"/>')
    s.append(text(cx, top + 92, label, 15))
    return "".join(s)


def bus(a, b, msgs):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux                      # 法向量
    horizontal = abs(dx) >= abs(dy)
    out = [f'<line x1="{a[0]}" y1="{a[1]}" x2="{b[0]}" y2="{b[1]}" stroke="{LINK}" stroke-width="1.3"/>']
    n = len(msgs)
    for k, (num, direction, label, kind) in enumerate(msgs):
        t = 0.10 + 0.80 * (k / (n - 1) if n > 1 else 0.5)
        cx, cy = a[0] + dx * t, a[1] + dy * t
        off = 6 if direction == "fwd" else -6
        p1 = (cx - ux * SEG / 2 + nx * off, cy - uy * SEG / 2 + ny * off)
        p2 = (cx + ux * SEG / 2 + nx * off, cy + uy * SEG / 2 + ny * off)
        if direction == "back":
            p1, p2 = p2, p1
        color = ERR if kind == "err" else INK
        dash = ' stroke-dasharray="6 4"' if kind in ("ret", "err") else ""
        out.append(f'<line x1="{p1[0]:.1f}" y1="{p1[1]:.1f}" x2="{p2[0]:.1f}" y2="{p2[1]:.1f}" '
                   f'stroke="{color}" stroke-width="1.5"{dash} marker-end="url(#arr{kind})"/>')
        # 标签：横排，落在链的一侧，交替避让
        side = 1 if k % 2 == 0 else -1
        if horizontal:
            out.append(text(cx, cy + side * LABEL_OFF + (4 if side > 0 else -4),
                            f"{num}. {label}", 12.5, "middle", fill=color))
        else:
            ax = cx + side * LABEL_OFF
            out.append(text(ax, cy + 4, f"{num}. {label}", 12.5,
                            "start" if side > 0 else "end", fill=color))
    return "".join(out)


def selfmsg(x, y, label, num, up=True):
    if up == "right":
        path = f'M {x} {y} L {x + 70} {y} L {x + 70} {y - 50} L {x + 6} {y - 50}'
        return (f'<path d="{path}" fill="none" stroke="{INK}" stroke-width="1.4" marker-end="url(#arrcall)"/>'
                + text(x + 80, y - 54, f"{num}. {label}", 12.5, "start"))
    if up:
        path = f'M {x} {y} L {x} {y - 52} L {x + 70} {y - 52} L {x + 70} {y - 6}'
        return (f'<path d="{path}" fill="none" stroke="{INK}" stroke-width="1.4" marker-end="url(#arrcall)"/>'
                + text(x + 35, y - 60, f"{num}. {label}", 12.5))
    path = f'M {x} {y} L {x - 70} {y} L {x - 70} {y + 46} L {x - 6} {y + 46}'
    return (f'<path d="{path}" fill="none" stroke="{INK}" stroke-width="1.4" marker-end="url(#arrcall)"/>'
            + text(x - 78, y + 30, f"{num}. {label}", 12.5, "start"))


def svg(body):
    defs = ('<defs>'
            '<marker id="arrcall" viewBox="0 0 10 10" refX="9.5" refY="5" markerWidth="8" markerHeight="8" '
            'orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#111111"/></marker>'
            '<marker id="arrret" viewBox="0 0 10 10" refX="9.5" refY="5" markerWidth="8" markerHeight="8" '
            'orient="auto"><path d="M1,1 L9,5 L1,9" fill="none" stroke="#111111" stroke-width="1.5"/></marker>'
            '<marker id="arrerr" viewBox="0 0 10 10" refX="9.5" refY="5" markerWidth="8" markerHeight="8" '
            'orient="auto"><path d="M1,1 L9,5 L1,9" fill="none" stroke="#B03A2E" stroke-width="1.5"/></marker>'
            '</defs>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
            f'{defs}<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>{body}</svg>')


def main():
    b = []
    # ---------------- 对象 ----------------
    b.append(actor(110, 880, "学习者"))
    b.append(box(450, 842, 240, 78, ":AgentAPI", "«boundary»"))
    b.append(box(980, 842, 220, 78, ":Copilot", "«control»"))
    b.append(box(930, 210, 280, 78, ":CapabilityRouter", "«control»"))
    b.append(box(1240, 1400, 310, 78, ":ConversationRepo", "«entity»"))
    b.append(box(1660, 842, 250, 78, ":Orchestrator", "«control»"))
    b.append(box(1730, 1400, 310, 78, ":KnowledgeRetriever", "«control»"))
    b.append(box(1680, 470, 250, 78, ":ModelGateway", "«control»"))
    b.append(box(2160, 445, 220, 92, ":LLMProvider", "«interface»"))

    # ---------------- 链与消息 ----------------
    b.append(bus((166, 880), (450, 880), [
        (1, "fwd", "POST /agent/chat", "call"),
        (2, "back", ":ERR 422", "err"),
        (26, "back", ":ERR 502", "err"),
        (35, "back", ":ERR 500", "err"),
        (37, "back", ":OK 200", "ret"),
    ]))

    b.append(bus((690, 880), (980, 880), [
        (3, "fwd", "handle()", "call"),
        (25, "back", ":ERR", "err"),
        (34, "back", ":ERR", "err"),
        (36, "back", ":OK(CopilotTurn)", "ret"),
    ]))

    b.append(bus((1090, 842), (1090, 288), [
        (6, "fwd", "route()", "call"),
        (11, "back", ":OK(route=chat)", "ret"),
    ]))

    b.append(bus((1090, 920), (1290, 1400), [
        (4, "fwd", "loadOrCreate()", "call"),
        (5, "back", ":OK(conversation)", "ret"),
        (30, "fwd", "commit()", "call"),
        (31, "back", ":OK", "ret"),
        (32, "back", ":ERR(SQLA)", "err"),
        (33, "fwd", "rollback()", "err"),
    ]))

    b.append(bus((1215, 880), (1660, 880), [
        (12, "fwd", "chat(turn)", "call"),
        (24, "back", ":ERR", "err"),
        (29, "back", ":OK(turn)", "ret"),
    ]))

    b.append(bus((1785, 842), (1785, 548), [
        (19, "fwd", "chat(multi_turn)", "call"),
        (22, "back", ":OK(Completion)", "ret"),
        (23, "back", ":ERR(LLMError)", "err"),
    ]))

    b.append(bus((1930, 520), (2160, 505), [
        (20, "fwd", "chat(messages)", "call"),
        (21, "back", ":OK(text)", "ret"),
    ]))

    b.append(bus((1690, 956), (1435, 1400), [
        (13, "fwd", "appendMessage(user)", "call"),
        (14, "back", ":OK", "ret"),
        (27, "fwd", "appendMessage(assistant)", "call"),
        (28, "back", ":OK", "ret"),
    ]))

    b.append(bus((1840, 920), (1870, 1400), [
        (15, "fwd", "retrieve(topK=3)", "call"),
        (16, "back", ":OK(context)", "ret"),
        (17, "back", ":ERR(Exception)", "err"),
    ]))

    b.append(bus((1210, 250), (1680, 470), [
        (7, "fwd", "chat(AGENT_ROUTE)", "call"),
        (8, "back", ":OK(route)", "ret"),
        (9, "back", ":ERR(LLMError)", "err"),
    ]))

    # ---------------- 自消息 ----------------
    b.append(selfmsg(1150, 250, "本地规则先验（source=fallback）", 10, up=True))
    b.append(selfmsg(1905, 905, "降级 context=\"\"，本轮继续", 18, up="right"))

    # ---------------- 图例 ----------------
    lx, ly = 250, 1380
    b.append(f'<rect x="{lx}" y="{ly}" width="470" height="130" fill="#ffffff" stroke="#8FA0B3" stroke-dasharray="4 4"/>')
    b.append(f'<line x1="{lx + 18}" y1="{ly + 30}" x2="{lx + 78}" y2="{ly + 30}" stroke="{INK}" stroke-width="1.5" marker-end="url(#arrcall)"/>')
    b.append(text(lx + 92, ly + 35, "调用消息（编号＝顺序图编号）", 12.5, "start"))
    b.append(f'<line x1="{lx + 18}" y1="{ly + 64}" x2="{lx + 78}" y2="{ly + 64}" stroke="{INK}" stroke-width="1.5" stroke-dasharray="6 4" marker-end="url(#arrret)"/>')
    b.append(text(lx + 92, ly + 69, "返回消息（:OK）", 12.5, "start"))
    b.append(f'<line x1="{lx + 18}" y1="{ly + 98}" x2="{lx + 78}" y2="{ly + 98}" stroke="{ERR}" stroke-width="1.5" stroke-dasharray="6 4" marker-end="url(#arrerr)"/>')
    b.append(text(lx + 92, ly + 103, "异常 / 回滚（:ERR）", 12.5, "start", fill=ERR))
    b.append(text(lx + 18, ly - 12, "图例", 13, "start"))

    b.append(text(W / 2, H - 30, "通信图：对话即入口 —— 一轮提问（chat 能力，含异常分支）", 17))

    out = Path(__file__).parent / "out"
    out.mkdir(exist_ok=True)
    (out / "comm_chat.svg").write_text(svg("".join(b)), encoding="utf-8")
    print("wrote comm_chat.svg")


if __name__ == "__main__":
    main()
