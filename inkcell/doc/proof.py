# -*- coding: utf-8 -*-
"""inkcell proof —— 嵌入前先审文案（纯文本）。

    渲染之前把"每个条目最终会写成什么"摊成纯文本，量一遍：

      * 每条目合并成几段、多少字，按当前字号需要几行；
      * 格子给了几个空行，够不够（差 / 余）；
      * 条目内的重复句（同一件事说了两遍是最常见的问题）；
      * 段落每句都另起一行（用户明确不想要：心得/体会应该是连贯的一段）。

    inkcell proof --project . [--out work/copy.txt] [--body-pt 12]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

from inkcell.paths import load_project

SPLIT = re.compile(r"(?<=[。；;])")


def _is_formula(s: str) -> bool:
    """公式行：等号/异或为主，不是散文。"""
    if "=" in s or "⊕" in s:
        return True
    ascii_ratio = sum(1 for c in s if ord(c) < 128) / max(1, len(s))
    return ascii_ratio > 0.4


def _sentences(text: str) -> list[str]:
    out = []
    for para in text:
        for s in SPLIT.split(para):
            s = s.strip()
            if len(s) >= 12 and not _is_formula(s):
                out.append(s)
    return out


def _norm(s: str) -> str:
    return re.sub(r"[\s，。；：、（）()“”\"'·\-—…]", "", s)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=Path, default=Path("."))
    ap.add_argument("--out", type=Path, default=None, help="把文案写成纯文本（默认 work/copy.txt）")
    ap.add_argument("--body-pt", type=float, default=12.0)
    ap.add_argument("--dup", type=float, default=0.55, help="相似度超过这个值算重复句")
    args = ap.parse_args()

    proj = load_project(args.project)
    fills = json.load(open(proj.fill_data, encoding="utf-8"))
    if not any(isinstance(v, dict) and "fill" in v for v in fills.values()):
        fills = {"": {"fill": fills}}

    out_path = args.out or (proj.work / "copy.txt")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    problems: list[str] = []

    for sec, exp in fills.items():
        for item, payload in exp["fill"].items():
            text = payload.get("text") or []
            if not text:
                continue
            chars = sum(len(t) for t in text)
            per_line = int(459 / args.body_pt)
            need = max(1, -(-chars // per_line))
            n_para = len(text)
            lines += [f"### {sec} / {item}".rstrip(" /"), ""]
            for t in text:
                lines += [t, ""]
            lines += [f"〔{chars} 字 · {n_para} 段 · 约需 {need} 行（每行 ~{per_line} 字）〕", "", "-" * 40, ""]

            prose = [t for t in text if not _is_formula(t)]
            if len(prose) > 2 and sum(len(t) for t in prose) / len(prose) < 45:
                problems.append(f"{sec} / {item}：{n_para} 段但平均每段只有 {chars // n_para} 字"
                                f"（心得/体会应按段落连贯书写，别每句另起一行）")
            sents = _sentences(text)
            for i in range(len(sents)):
                for j in range(i + 1, len(sents)):
                    a, b = _norm(sents[i]), _norm(sents[j])
                    if not a or not b:
                        continue
                    r = SequenceMatcher(None, a, b).ratio()
                    if r >= args.dup:
                        problems.append(f"{sec} / {item}：重复句（{r:.0%}）\n"
                                        f"    A: {sents[i]}\n    B: {sents[j]}")

    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"文案：{out_path}（{sum(1 for x in lines if x and not x.startswith(('─', '-')))} 行）")
    if problems:
        print(f"\n发现 {len(problems)} 处问题：")
        for p in problems:
            print(" -", p)
    else:
        print("\n没有发现重复句/碎段落问题。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
