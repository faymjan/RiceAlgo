"""Simple WCAG contrast audit for the UI theme.

- Parses the :root CSS variables in web_static/style.css
- Computes contrast ratios for common foreground/background pairs

Targets (WCAG 2.1 AA):
- Normal-sized text: >= 4.5
- Large text / UI components: >= 3.0

Run:
  python tools/contrast_audit.py

Exit code:
  0 if all checks pass, 2 otherwise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple


CSS_PATH = Path(__file__).resolve().parents[1] / "web_static" / "style.css"


def _parse_color(value: str) -> Tuple[float, float, float, float]:
    v = value.strip()

    if v.startswith("var("):
        raise ValueError(f"Unresolved var() not supported here: {value}")

    if v.startswith("#") and len(v) == 7:
        r = int(v[1:3], 16)
        g = int(v[3:5], 16)
        b = int(v[5:7], 16)
        return float(r), float(g), float(b), 1.0

    v2 = v.replace(" ", "")
    m = re.match(r"rgba\((\d+),(\d+),(\d+),([0-9.]+)\)", v2)
    if m:
        r, g, b, a = m.groups()
        return float(r), float(g), float(b), float(a)

    m = re.match(r"rgb\((\d+),(\d+),(\d+)\)", v2)
    if m:
        r, g, b = m.groups()
        return float(r), float(g), float(b), 1.0

    raise ValueError(f"Unsupported color literal: {value!r}")


def _blend(fg: Tuple[float, float, float, float], bg: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    fr, fg_, fb, fa = fg
    br, bg_, bb, ba = bg

    a = fa + ba * (1.0 - fa)
    if a <= 0:
        return 0.0, 0.0, 0.0, 0.0

    r = (fr * fa + br * ba * (1.0 - fa)) / a
    g = (fg_ * fa + bg_ * ba * (1.0 - fa)) / a
    b = (fb * fa + bb * ba * (1.0 - fa)) / a
    return r, g, b, 1.0


def _rel_lum(rgb: Tuple[float, float, float]) -> float:
    def f(c: float) -> float:
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _contrast(c1: Tuple[float, float, float], c2: Tuple[float, float, float]) -> float:
    l1 = _rel_lum(c1)
    l2 = _rel_lum(c2)
    L1, L2 = (l1, l2) if l1 >= l2 else (l2, l1)
    return (L1 + 0.05) / (L2 + 0.05)


def _extract_root_vars(css: str) -> Dict[str, str]:
    m = re.search(r":root\s*\{([\s\S]*?)\}\s*", css)
    if not m:
        raise RuntimeError("Cannot find :root block in CSS")

    root_block = m.group(1)
    vars_: Dict[str, str] = {}

    for raw in root_block.splitlines():
        line = raw.strip()
        if not line.startswith("--") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        v = v.split(";", 1)[0].strip()
        vars_[k.strip()] = v

    return vars_


def _resolve_var(name: str, vars_: Dict[str, str], _depth: int = 0) -> str:
    if _depth > 10:
        raise ValueError(f"var() recursion too deep for {name}")
    v = vars_[name]
    m = re.fullmatch(r"var\((--[\w-]+)\)", v)
    if m:
        return _resolve_var(m.group(1), vars_, _depth=_depth + 1)
    return v


@dataclass(frozen=True)
class Check:
    name: str
    fg: str
    bg: str
    min_ratio: float


def main() -> int:
    css = CSS_PATH.read_text(encoding="utf-8")
    vars_ = _extract_root_vars(css)

    def color(var_name: str) -> Tuple[float, float, float, float]:
        literal = _resolve_var(var_name, vars_)
        return _parse_color(literal)

    bg_page = color("--bg-page")
    # bg-muted is semi-transparent over page; compute effective color
    bg_muted_eff = _blend(color("--bg-muted"), bg_page)

    checks = [
        Check("text-main on bg-page", "--text-main", "--bg-page", 4.5),
        Check("text-sub on bg-page", "--text-sub", "--bg-page", 4.5),
        Check("text-muted on bg-page", "--text-muted", "--bg-page", 4.5),
        Check("text-main on bg-card", "--text-main", "--bg-card", 4.5),
        Check("text-sub on bg-card", "--text-sub", "--bg-card", 4.5),
        Check("text-muted on bg-card", "--text-muted", "--bg-card", 4.5),
        # muted region
        Check("text-main on bg-muted(effective)", "--text-main", "__BG_MUTED_EFF__", 4.5),
        Check("text-sub on bg-muted(effective)", "--text-sub", "__BG_MUTED_EFF__", 4.5),
        Check("text-muted on bg-muted(effective)", "--text-muted", "__BG_MUTED_EFF__", 4.5),
        # buttons / accents
        Check("text-inverse on primary", "--text-inverse", "--primary", 4.5),
        Check("text-inverse on accent", "--text-inverse", "--accent", 4.5),
        # borders as UI component (3.0)
        Check("border-default vs bg-card", "--border-default", "--bg-card", 3.0),
        Check("border-default vs bg-page", "--border-default", "--bg-page", 3.0),
    ]

    def rgb(c: Tuple[float, float, float, float]) -> Tuple[float, float, float]:
        return c[0], c[1], c[2]

    def resolve_side(token: str) -> Tuple[float, float, float, float]:
        if token == "__BG_MUTED_EFF__":
            return bg_muted_eff
        return color(token)

    failures = 0
    print(f"CSS: {CSS_PATH}")
    print("---")

    for chk in checks:
        fg = resolve_side(chk.fg)
        bg = resolve_side(chk.bg)

        ratio = _contrast(rgb(fg), rgb(bg))
        ok = ratio >= chk.min_ratio
        if not ok:
            failures += 1
        status = "OK" if ok else "FAIL"
        print(f"{status:4}  {ratio:5.2f}x  (min {chk.min_ratio:>3.1f})  {chk.name}")

    if failures:
        print("---")
        print(f"FAILED: {failures} check(s)")
        return 2

    print("---")
    print("All checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

