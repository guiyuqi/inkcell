# -*- coding: utf-8 -*-
"""hw/slot.py —— 按"行"渲染手写内容：一行一张图，字绝不跨界。

为什么要按行渲染而不是切图：
  从一整张图上横着切条，刀口会落在字上（字被切成上下两半）。
  这里改成"每一行单独画一张"，字永远在自己那一条里，
  条与条之间哪怕有几十分之一毫米的缝，也只会落在空白处。

对外两个函数：
  render_figure(...) -> 整格一张图（电路图那种，不分条）
  render_bands(...)  -> 每个空行一张图（文字 / 手列真值表）
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from .core import Hand, Ink, Paper
from .layout import Style, Writer
from .typo import atoms as make_atoms, break_lines, clean_inline


def _canvas(w_pt: float, h_pt: float, dpi: int, noise: int) -> tuple[Paper, int, int]:
    k = dpi / 72.0
    W, H = max(24, int(w_pt * k)), max(24, int(h_pt * k))
    paper = Paper(dpi=dpi, size_mm=(w_pt / 72.0 * 25.4, h_pt / 72.0 * 25.4),
                  grain=noise, speckles=int(noise) * 40 if noise else 0)
    return paper, W, H


def _make_writer(paper: Paper, W: int, H: int, hand: Hand, seed: int, bold: int,
                 body_px: int, book=None) -> Writer:
    style = Style(body=body_px, pitch=1.45, margin_l=max(4, int(body_px * 0.30)),
                  margin_r=int(body_px * 1.35),
                  margin_t=0, margin_b=0, indent_chars=2.0, para_gap=0.0)
    w = Writer(hand=hand, paper=paper, style=style, ink=Ink(bold=bold), seed=seed,
               keep_with_next=1)
    if book is not None:
        w.book = book                            # 真迹字库（HybridBook）
    w.ensure = lambda *a, **kw: None             # type: ignore[method-assign]
    w._new_page = lambda *a, **kw: None          # type: ignore[method-assign]
    return w


def _safe(img: Image.Image, pad_x: int = 12, pad_y: int = 6) -> Image.Image:
    """兜底：横向保证留 pad_x，纵向只留 pad_y。

    纵向不能留太多：一行的画布高度就等于行高（12pt 的字在 12.6pt 的画布里），
    纵向给 12px 会把字整体缩小一半（用户看到"字变小/像被切"就是这个原因）。
    横向画布很宽，留 12px 完全没负担。只缩一次墨迹，绝不反复缩。
    """
    a = np.asarray(img.convert("L"))
    ink = a < 128
    if not ink.any():
        return img
    ys, xs = np.where(ink)
    W, H = img.size
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
    ink_w, ink_h = x1 - x0 + 1, y1 - y0 + 1
    avail_w, avail_h = max(1, W - 2 * pad_x), max(1, H - 2 * pad_y)
    bg = (255, 255, 255) if img.mode == "RGB" else 0

    if ink_w <= avail_w and ink_h <= avail_h:
        dx = pad_x - x0 if x0 < pad_x else (W - pad_x - 1) - x1 if x1 > W - pad_x - 1 else 0
        dy = pad_y - y0 if y0 < pad_y else (H - pad_y - 1) - y1 if y1 > H - pad_y - 1 else 0
        if dx == 0 and dy == 0:
            return img
        out = Image.new(img.mode, (W, H), bg)
        out.paste(img, (dx, dy))
        return out

    f = min(avail_w / ink_w, avail_h / ink_h)
    crop = img.crop((x0, y0, x1 + 1, y1 + 1))
    nw, nh = max(1, int(crop.width * f)), max(1, int(crop.height * f))
    small = crop.resize((nw, nh), Image.LANCZOS)
    out = Image.new(img.mode, (W, H), bg)
    # 横向保持原来的起笔位置（只按比例缩），**不要居中** ——
    # 居中会把整行往右推（行首缩进最多差 250px，看起来就是每行都不对齐）。
    px = int(round(x0 * f))
    py = (H - nh) // 2                      # 纵向居中：让上下留白相等
    px = max(pad_x, min(px, W - pad_x - nw))
    py = max(pad_y, min(py, H - pad_y - nh))
    out.paste(small, (px, py))
    return out


def _touches_edge(img: Image.Image, tol: int = 2) -> bool:
    """墨迹贴到**右**边 = 行尾有字被画到画布外、裁掉了。

    左边不算：续行本来就从左边距起笔，字形的左侧可以略出界一点点，
    那是正常的（而且左边的字没有被切）。
    """
    a = np.asarray(img.convert("L"))
    ink = a < 128
    if not ink.any():
        return False
    xs = np.where(ink)[1]
    return bool(xs.max() >= a.shape[1] - 1 - tol)


def _flat(w: Writer, W: int, H: int) -> Image.Image:
    page = w.pages[0].crop((0, 0, W, H))
    base = Image.new("RGB", (W, H), (255, 255, 255))
    base.paste(page, (0, 0))
    return base


def _logical_lines(fill: dict, body_px: int, hand: Hand, text_w: float, book=None,
                   stats: dict | None = None):
    """把一格内容排成"逻辑行"，每行 = ['p', 原子] 或 ['t', [(原子, x), ...]]。

    量宽度必须走**实际要画的那套字**（book），否则真迹字距和字体不同，
    断行会算错、行尾会超出或空一大截。
    """
    out: list[tuple[str, object]] = []
    def _with_gaps(fn):
        """在基本宽度上补上 Writer 画的时候会在"中英交界"多塞的空隙。"""
        def wrap(t: str) -> float:
            w = fn(t)
            prev = None
            for ch in t:
                kind = "latin" if (ord(ch) < 128 and not ch.isspace()) else "cjk"
                if prev is not None and prev != kind and "latin" in (prev, kind):
                    w += body_px * 0.11
                prev = kind
            return w
        return wrap

    if book is None:
        # 没有字库时才需要字体来量宽度；有字库就按字库的 advance 量，
        # 这样 "没有回落字体" 也能跑（只要求字库覆盖所有字）。
        font = hand._font(0, body_px)

        def meas(s: str) -> float:
            return font.getlength(s)

    else:
        def meas(s: str) -> float:
            tot = 0.0
            for ch in s:
                tot += body_px * 0.5 if ch == " " else book.get(ch, body_px, 0).advance
            return tot

    def para(text: str) -> None:
        t = clean_inline(text)
        if not t:
            return
        at = make_atoms(t, meas)
        ind = body_px * 2.0
        for n, ln in enumerate(break_lines(at, text_w, first_indent=ind)):
            out.append(("p", (ln, ind if n == 0 else 0.0)))

    meas = _with_gaps(meas)

    for line in fill.get("lead", []):
        para(line)

    if fill.get("table"):
        rows = fill["table"]
        ncol = max(len(r) for r in rows)
        rows = [[clean_inline(c) for c in (r + [""] * (ncol - len(r)))] for r in rows]
        widths = [max(meas(r[j]) for r in rows) for j in range(ncol)]
        gap = body_px * 0.95
        total = sum(widths) + gap * (ncol - 1)
        # 列太宽就把列间距收紧，绝不让最后一列冲出画面（右边会被裁掉）
        if total > text_w and ncol > 1:
            gap = max(body_px * 0.30, (text_w - sum(widths)) / (ncol - 1))
            total = sum(widths) + gap * (ncol - 1)
        if stats is not None:
            stats["tbl_w"] = max(stats.get("tbl_w", 0.0), total)
        x0 = (text_w - total) / 2 if total < text_w * 0.92 else 0.0
        colx, acc = [], x0
        for wd in widths:
            colx.append(acc)
            acc += wd + gap
        out.append(("blank", None))
        for row in rows:
            cells = []
            for c, cell in enumerate(row):
                if not cell:
                    continue
                lw = meas(cell)
                cells.append((make_atoms(cell, meas),
                              colx[c] + (widths[c] - lw) / 2))
            out.append(("t", cells))

    for line in fill.get("text", []):
        para(line)
    return out


def _plan_all(fill: dict, w_pt: float, band_pts: list[float], hand: Hand,
              body_pt: float, book, span_fixed, dpi: int, extra_px: int = 0,
              allow_spill: bool = True):
    """排一次版但不画：返回 (逻辑行, 每条占几行, 总占用, 字号, 像素字号)。"""
    k = dpi / 72.0
    n_bands = len(band_pts)
    # 模板里各条目留白行的高度并不相同（有 18pt 的，也有 12.6pt 的），
    # 所以字号只做个安全上限，不能再按"最小行高/1.55"往下压 ——
    # 一压就变成 8pt、一屏只写五行、下面大片空白（这就是"心得写不满"的真凶）。
    body_pt = min(body_pt, 16.0)
    items, spans, used, stats, avail = [], [], 0, {}, 0.0
    for _ in range(40):
        body_px = max(8, int(body_pt * k))
        avail = w_pt * k - body_px * 1.95 - extra_px
        stats = {}
        items = _logical_lines(fill, body_px, hand, avail, book=book, stats=stats)
        if len(items) > n_bands:
            items = [it for it in items if it[0] != "blank"]
        # 行距：能塞满就用更大的行距（1~3 个空行），塞不下就 1
        if span_fixed:
            span = max(1, min(int(span_fixed), n_bands))
        else:
            span = max(1, min(3, n_bands // max(1, len(items))))
        spans = [(1 if it[0] in ("t", "blank") else span) for it in items]
        used = sum(spans)
        # allow_spill：行数超出格子**不算问题**（filler 会补行），
        # 只有"表格比版心还宽"才需要缩字号。空行数只是起排位置，不是篇幅上限。
        if (used <= n_bands or allow_spill) and stats.get("tbl_w", 0) <= avail:
            break
        if body_pt <= 7.0:
            break
        body_pt *= 0.94
    return items, spans, used, body_pt, max(8, int(body_pt * k))


def plan_bands(fill: dict, w_pt: float, band_pts: list[float], hand: Hand,
               body_pt: float = 11.0, book=None, span_fixed=None, dpi: int = 300,
               allow_spill: bool = True
               ) -> tuple[int, int, float]:
    """只算不画：返回 (需要占用几个空行, 逻辑行数, 用到的字号)。

    格子不够长时 filler 用它先补空行（spill），就不用裁内容、也不用缩到看不清。
    """
    if not fill or not band_pts:
        return 0, 0, body_pt
    items, spans, used, bp, _ = _plan_all(fill, w_pt, band_pts, hand, body_pt,
                                          book, span_fixed, dpi, allow_spill=allow_spill)
    return used, len(items), bp


def render_bands(fill: dict, w_pt: float, band_pts: list[float],
                 hand: Hand, seed: int = 0, dpi: int = 300, bold: int = 1,
                 noise: int = 4, body_pt: float = 11.0, book=None,
                 span_fixed: int | None = None, top_align: bool = True
                 ) -> list[tuple[int, int, Image.Image]]:
    """每个空行一张图（返回到 band_pts 等长的列表，None = 该行留白）。

    一"条"可以占多个空行（span>1），这样表格行、心得行就能写得大一点；
    仍然是一整块图钉在第一个空行上，不切图，所以不会切到字。
    """
    out: list[tuple[int, int, Image.Image]] = []
    if not fill or not band_pts:
        return out
    k = dpi / 72.0
    n_bands = len(band_pts)
    base_body_pt = body_pt
    out = []

    # 字被画到画布边外 = 被裁：宁可把这一格的行宽再收一点重排，也不能切字。
    for attempt in range(6):
        extra_px = int(base_body_pt * k * 0.30 * attempt)
        items, rows_span, used, body_pt, body_px = _plan_all(
            fill, w_pt, band_pts, hand, base_body_pt, book, span_fixed, dpi,
            extra_px=extra_px)
        if not items:
            return []
        if used > n_bands and attempt == 0:
            print(f"   ⚠ {used} 行占用 > {n_bands} 个空行（已缩到 {body_pt:.1f}pt）", flush=True)

        # 除不尽（17 个空行放 7 行）改成按比例铺满；表格不铺。
        if span_fixed is None and not fill.get("table") and len(items) >= 2:
            kk = len(items)
            base, rem = divmod(n_bands, kk)
            if base >= 1:
                rows_span = [base] * kk
                for i in range(kk - rem, kk):
                    rows_span[i] += 1
                used = sum(rows_span)

        total = used
        top = 0 if top_align else max(0, (n_bands - min(total, n_bands)) // 2)
        out = []
        clamped = False
        pos = top
        for item, sp in zip(items, rows_span):
            kind, payload = item
            if pos + sp > n_bands:
                break
            bi = pos
            pos += sp
            if kind == "blank":
                continue
            h_pt = sum(band_pts[bi:bi + sp])
            paper, W, H = _canvas(w_pt, h_pt, dpi, noise)
            # 字号由**行高**反算，而不是由字号推出高度 —— 这就是"一个字一个框"：
            # 汉字的墨迹高约 0.86 em，留出 10% 上下白边，字就物理上不可能顶到框外。
            draw_px = max(8, int(min(body_px * (0.92 if kind == "p" else 0.80),
                                     H * 0.74)))
            w = _make_writer(paper, W, H, hand, seed + bi * 31, bold, draw_px, book=book)
            base_y = float(H * 0.76)          # 基线固定在框高的 76%，上下各留白
            w.y = base_y
            if kind == "p":
                atoms_line, ind = payload                        # type: ignore[misc]
                jitter = float(np.random.default_rng(seed + bi).normal(0.0, body_px * 0.10))
                w._draw_line(atoms_line, ind + jitter, base_y, draw_px)
            else:
                for cell_atoms, x in payload:                    # type: ignore[misc]
                    w._draw_line(cell_atoms, float(x), base_y, draw_px)
            flat = _flat(w, W, H)
            clamped = clamped or (kind == "p" and getattr(w, "clamped", False))
            if kind != "p" and _touches_edge(flat):
                # 表格行：列位置是按文字宽度算的，某个格子画出来略宽就会顶到右边。
                # 改用更宽的画布重画这一行，再等比缩回原宽度 —— 宽度不变、一个字都不裁。
                paper2, W2, _H2 = _canvas(w_pt * 1.30, h_pt, dpi, noise)
                w2 = _make_writer(paper2, W2, H, hand, seed + bi * 31, bold, body_px, book=book)
                w2.y = base_y
                if kind == "p":
                    atoms_line, ind = payload                    # type: ignore[misc]
                    w2._draw_line(atoms_line, ind, base_y, draw_px)
                else:
                    for cell_atoms, x in payload:                # type: ignore[misc]
                        w2._draw_line(cell_atoms, float(x), base_y, draw_px)
                wide = _flat(w2, W2, H)
                flat = wide.resize((W, H), Image.LANCZOS)
            out.append((bi, sp, flat))

        if not clamped and not any(_touches_edge(img) for _, _, img in out):
            break
        if attempt == 5:
            pass    # 已夹紧、没有裁字；只是 wrap 略宽，留着不影响交付
    return [(bi, sp, _safe(img)) for bi, sp, img in out]



def load_code(names: list[str], src_dir: Path) -> list[str]:
    """读 VHDL 源码，返回要贴进 Word 的行（保留缩进与注释）。"""
    out: list[str] = []
    for n in names:
        p = src_dir / n
        if not p.exists():
            continue
        out.append(f"-- ======== {n} ========")
        out.extend(p.read_text(encoding="utf-8").rstrip("\n").splitlines())
        out.append("")
    return out


def render_figure(fill: dict, w_pt: float, h_pt: float, fig_dir: Path | None,
                  dpi: int = 300) -> Image.Image | None:
    """整格一张图（电路图）：不分条，避免把线条切开。"""
    if not fill or not fill.get("figure") or not fig_dir:
        return None
    p = fig_dir / fill["figure"]
    if not p.exists():
        return None
    k = dpi / 72.0
    W, H = int(w_pt * k), int(h_pt * k)
    img = Image.open(p).convert("RGB")
    scale = min(W / img.width, (H * 0.96) / img.height)
    img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                     Image.LANCZOS)
    base = Image.new("RGB", (W, H), (255, 255, 255))
    base.paste(img, ((W - img.width) // 2, max(0, (H - img.height) // 2)))
    return base
