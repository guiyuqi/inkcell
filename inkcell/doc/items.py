# -*- coding: utf-8 -*-
"""inkcell items —— 第一步：读模板，把"要写的条目 + 预算"量化成 JSON。

    inkcell items --project . --body-pt 12

做的事：
  * 扫模板 docx，认出章节（实验一/一、/二、…）与条目（1. / 一、/（…））；
  * 每个条目数它后面有几个空行（跳过"（根据…可附页）"这类说明）；
  * 按空行高度和字号算出预算：能放几行、每行几字、目标字数；
  * 如果 data/fill_data.json 已经有内容，就标出 filled / short / empty。

产物 `data/plan.json`：预算表。**先审这张表，再写文本**，
写完用 `inkcell proof` 看段落与重复句，最后 `inkcell fill` 嵌进文档。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from docx import Document

from inkcell.doc.filler import is_blank, norm, text_width_pt, line_height_pt
from inkcell.paths import load_project

SEC = re.compile(r"^(实验[一二三四五六七八九十]+|[一二三四五六七八九十]+、)")
ITEM = re.compile(r"^([一二三四五六七八九十]+、|\d+[\.．、]|（[^）]{2,12}）)")
NOTE = ("（", "(")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=Path, default=Path("."))
    ap.add_argument("--docx", type=Path, default=None,
                    help="模板（默认 <project>/src_docx 里第一个 docx）")
    ap.add_argument("--out", type=Path, default=None, help="默认 data/plan.json")
    ap.add_argument("--body-pt", type=float, default=12.0)
    ap.add_argument("--span", type=int, default=2, help="预算按几条空行写一行")
    ap.add_argument("--min-bands", type=int, default=2,
                    help="少于这么多空行的条目不算格子（器件的 1 行留白是排版，不是要写的）")
    args = ap.parse_args()

    proj = load_project(args.project)
    if args.docx:
        docx = Path(args.docx)
    else:
        # 优先 tpl*.docx（学校模板），别被工作目录里的其它 docx 抢走
        cands = sorted(proj.src_docx.glob("*.docx"))
        docx = next((c for c in cands if c.stem.startswith("tpl")), cands[0] if cands else None)
    if not docx or not docx.exists():
        print(f"!! 找不到模板 docx：{proj.src_docx}", file=sys.stderr)
        return 2
    doc = Document(str(docx))
    paras = doc.paragraphs

    have, have_payload = {}, {}
    if proj.fill_data.exists():
        raw = json.load(open(proj.fill_data, encoding="utf-8"))
        for sec, exp in raw.items():
            fill = exp.get("fill", exp) if isinstance(exp, dict) else {}
            for item, payload in fill.items():
                have[(norm(sec), norm(item))] = sum(
                    len(x) for x in (payload.get("text") or []))
                have_payload[(norm(sec), norm(item))] = payload

    rows, section = [], ""
    i, n = 0, len(paras)
    while i < n:
        t = norm(paras[i].text)
        if not t:
            i += 1
            continue
        if len(t) < 40 and SEC.match(t) and not ITEM.match(t) or \
                (len(t) < 24 and t.startswith("实验")):
            section = t
        caption = bool(re.fullmatch(r"[（(][^）)]{2,20}[）)]", t))
        if caption and i + 1 < n and is_blank(paras[i + 1]):
            i += 1          # 说明行属于上一个条目，不单独算格子
            continue
        if len(t) <= 40 and ITEM.match(t):
            k = i + 1
            while k < n and not is_blank(paras[k]) and norm(paras[k].text)[:1] in NOTE:
                k += 1          # 跳过"（…可附页）"这类说明
            j = k
            while j < n and is_blank(paras[j]):
                j += 1
            bands = j - k
            if bands >= args.min_bands:
                width = text_width_pt(doc, paras[k])
                h = line_height_pt(paras[k])
                cpl = max(8, int(width / args.body_pt))       # 每行能写几个字
                lines = max(1, bands // max(1, args.span))
                # 空行只是"起排位置"，不是篇幅上限：内容多就往下补行（spill），
                # 所以预算给一个"按格子算"的下界 + 一个"按内容"的常见下限。
                budget = max(lines * cpl, 240)
                payload = have_payload.get((norm(section), norm(t)))
                chars = have.get((norm(section), norm(t)), None)
                pl = payload or {}
                if pl.get("table") or pl.get("figure") or pl.get("code") or pl.get("append"):
                    status = "filled"          # 用表格/图/代码填的，不用写字
                elif chars is None:
                    status = "empty"
                elif chars == 0:
                    status = "empty"
                elif chars < budget * 0.8:
                    status = "short"
                elif pl.get("text") and all("=" in x or "⊕" in x for x in pl["text"]):
                    status = "formula"          # 公式条目：字数不能当预算
                elif chars > budget * 1.15:
                    status = "over"
                else:
                    status = "filled"
                rows.append({"section": section, "item": t, "bands": bands,
                             "band_pt": round(h, 1), "lines": lines,
                             "chars_per_line": cpl, "budget_chars": budget,
                             "chars": chars, "status": status,
                             "growable": True,
                             "note": "空行只是起排位置，写多了会补行，不是篇幅上限"})
            i = max(j, i + 1)
            continue
        i += 1

    out = args.out or (proj.data_dir / "plan.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    json.dump({"template": str(docx), "body_pt": args.body_pt, "span": args.span,
               "items": rows, "total_budget_chars": sum(r["budget_chars"] for r in rows)},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print(f"{'章节':16}{'条目':30}{'空行':>4}{'行':>3}{'字/行':>5}{'预算':>6}{'现有':>6}  状态")
    for r in rows:
        c = "-" if r["chars"] is None else r["chars"]
        flag = {"empty": "待写", "short": "偏短", "over": "超了",
                "filled": "OK", "formula": "公式"}[r["status"]]
        print(f"{r['section'][:14]:16}{r['item'][:28]:30}{r['bands']:>4}{r['lines']:>3}"
              f"{r['chars_per_line']:>5}{r['budget_chars']:>6}{str(c):>6}  {flag}")
    print(f"\n条目 {len(rows)} 个，总预算 {sum(r['budget_chars'] for r in rows)} 字 → {out}")
    todo = [r for r in rows if r["status"] in ("empty", "short")]
    if todo:
        print(f"还要写 {len(todo)} 条（合计约 {sum(r['budget_chars'] - (r['chars'] or 0) for r in todo)} 字）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
