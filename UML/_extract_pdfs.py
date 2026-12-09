import pypdf, os, sys

src = r"C:\Users\Curtain\Desktop\第4课_对象模型与Spec驱动的AI建模_v2_2.pdf"
out = r"D:\知识学习智能体\UML\_第4课_原文.txt"

reader = pypdf.PdfReader(src)
lines = []
lines.append(f"# 第4课课件原文提取（共 {len(reader.pages)} 页）\n")
for i, page in enumerate(reader.pages, 1):
    txt = page.extract_text() or ""
    lines.append(f"\n===== PDF第{i}页 =====\n")
    lines.append(txt)

open(out, "w", encoding="utf-8").write("\n".join(lines))
print("written:", out, "bytes:", os.path.getsize(out))
print("pages:", len(reader.pages))
