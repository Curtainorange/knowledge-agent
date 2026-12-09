# -*- coding: utf-8 -*-
"""处理移动端前后对比图：裁掉深色边、压暗非导航区、给导航条画框。"""
import os

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance

A = r"D:\知识学习智能体\output\认知副驾半月工作汇报-2026-10-29\assets"


def trim_dark(im: Image.Image, thr: int = 110) -> Image.Image:
    a = np.array(im.convert("RGB"))
    col = a.mean(axis=(0, 2))
    row = a.mean(axis=(1, 2))
    w, h = col.shape[0], row.shape[0]
    left = 0
    while left < w and col[left] < thr:
        left += 1
    right = w - 1
    while right > left and col[right] < thr:
        right -= 1
    top = 0
    while top < h and row[top] < thr:
        top += 1
    bottom = h - 1
    while bottom > top and row[bottom] < thr:
        bottom -= 1
    return im.crop((left, top, right + 1, bottom + 1))


def mark(src: str, dst: str, band_ratio, color, label):
    """band_ratio=(起, 止) 相对高度的比例，表示要保留原色 + 描框的导航条。"""
    im = trim_dark(Image.open(os.path.join(A, src)).convert("RGB"))
    w, h = im.size
    y0, y1 = int(h * band_ratio[0]), int(h * band_ratio[1])

    dim = ImageEnhance.Brightness(im).enhance(0.78)
    dim.paste(im.crop((0, y0, w, y1)), (0, y0))

    d = ImageDraw.Draw(dim)
    for i in range(4):
        d.rectangle([i, y0 + i, w - 1 - i, y1 - 1 - i], outline=color)

    out = os.path.join(A, dst)
    dim.save(out)
    print(dst, dim.size, "band", y0, y1, label)


if __name__ == "__main__":
    # before：导航被顶栏带到了页面最上方
    mark("m_before_nav.png", "m_before_marked.png", (0.0, 0.045), (229, 72, 77), "顶部导航")
    # after：导航回到页面底部
    mark("m_after_nav.png", "m_after_marked.png", (0.945, 1.0), (30, 79, 168), "底部导航")
