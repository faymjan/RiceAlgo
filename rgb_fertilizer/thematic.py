"""Thematic figure rendering.

Contract:
- Input: 2D numpy array `data`, optional `mask` (True for valid pixels)
- Output: ArcGIS-style A4 portrait thematic figure.
- Compatibility: If output_path ends with `.pdf`, we still generate a sibling
  `.png` (legacy front-end/tests expect this). We also try to generate `.pdf`
  for printing/report usage.

This module is intentionally independent from the core prescription pipeline.
"""

from __future__ import annotations

import os

import numpy as np
import matplotlib
import matplotlib.pyplot as plt
from matplotlib.colors import Normalize
from matplotlib.patches import Rectangle


# Configure CJK font fallback; safe no-op if fonts are missing.
try:
    matplotlib.rcParams["font.sans-serif"] = ["SimHei", "Microsoft YaHei", "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
except Exception:
    pass


def render_thematic_figure(
    data: np.ndarray,
    mask: np.ndarray | None,
    pix_area_m2: float | None,
    title: str,
    unit: str,
    cmap: str,
    output_path: str,
    *,
    is_discrete: bool = False,
    categories: dict[int, str] | None = None,
    bins: int = 5,
) -> None:
    """Render an A4 portrait thematic figure.

    Parameters
    ----------
    data:
      2D array to render.
    mask:
      Optional boolean mask; True means valid pixels.
    pix_area_m2:
      Pixel area (m²). If provided, we show effective area (ha) summary.
    title:
      Title string (Chinese supported if fonts installed).
    unit:
      Unit label, e.g. "kg/ha".
    cmap:
      Matplotlib colormap name.
    output_path:
      Desired path. Compatibility rules:
        - If endswith .pdf: always generate sibling .png, and try to also save .pdf
        - Else: save .png
    is_discrete/categories/bins:
      Discrete thematic rendering support.

    Notes
    -----
    We intentionally save via matplotlib to keep dependencies minimal.
    """
    arr = np.asarray(data)
    if arr.ndim != 2:
        raise ValueError("render_thematic_figure only supports 2D arrays")

    valid = np.isfinite(arr) if mask is None else (mask.astype(bool) & np.isfinite(arr))
    if not valid.any():
        return

    vals = arr[valid].astype(float)
    vmin = float(np.nanmin(vals))
    vmax = float(np.nanmax(vals))
    vmean = float(np.nanmean(vals))

    # A4 portrait
    a4_w_in, a4_h_in = 8.3, 11.7
    scale = 0.6
    dpi = 300

    fig = plt.figure(figsize=(a4_w_in * scale, a4_h_in * scale), dpi=dpi)
    try:
        fig.patch.set_facecolor("white")
        fig.add_artist(
            Rectangle(
                (0.03, 0.03),
                0.94,
                0.94,
                transform=fig.transFigure,
                linewidth=1.2,
                edgecolor="black",
                facecolor="none",
            )
        )

        main_title = title
        sub_title = None
        for left, right in [("（", "）"), ("(", ")")]:
            if left in title and title.endswith(right):
                base, inner = title.split(left, 1)
                main_title = base.strip()
                sub_title = inner[:-1].strip()
                break

        top_line = main_title
        bottom_line = ""
        if unit:
            bottom_line = f"{sub_title or main_title}（{unit}）" if sub_title else f"{unit}"
        elif sub_title:
            bottom_line = sub_title

        fig.text(0.5, 0.94, top_line, ha="center", va="center", fontsize=18, fontweight="bold")
        if bottom_line:
            fig.text(0.5, 0.91, bottom_line, ha="center", va="center", fontsize=12)

        indicator_label = main_title.split("图")[0] if "图" in main_title else main_title
        if unit:
            indicator_label = f"{indicator_label}（{unit}）"

        left_inner, right_inner, top_inner, bottom_inner = 0.03, 0.97, 0.90, 0.03

        map_left = left_inner + 0.18
        map_right = right_inner - 0.07
        map_bottom = bottom_inner + 0.14
        map_top = top_inner - 0.02
        map_width = map_right - map_left
        map_height = map_top - map_bottom

        cbar_width = 0.045
        cbar_left = left_inner + 0.02
        cbar_bottom = map_bottom
        cbar_height = map_height

        north_width = 0.045
        north_height = 0.18
        north_left = map_right + 0.015
        north_bottom = map_top - north_height - 0.02

        scale_width = map_width * 0.75
        scale_height = 0.03
        scale_left = map_left + (map_width - scale_width) / 2.0
        scale_bottom = bottom_inner + 0.06

        summary_x = left_inner + 0.02
        summary_y = bottom_inner + 0.02

        main_ax = fig.add_axes((map_left, map_bottom, map_width, map_height))
        data_show = np.where(valid, arr, np.nan)

        if is_discrete:
            im = main_ax.imshow(data_show, cmap=cmap, interpolation="nearest")
        else:
            im = main_ax.imshow(data_show, cmap=cmap, norm=Normalize(vmin=vmin, vmax=vmax), interpolation="nearest")

        main_ax.set_xticks([])
        main_ax.set_yticks([])
        for spine in main_ax.spines.values():
            spine.set_visible(True)
            spine.set_linewidth(1.1)
            spine.set_edgecolor("black")

        cax = fig.add_axes((cbar_left, cbar_bottom, cbar_width, cbar_height))
        cbar = fig.colorbar(im, cax=cax, orientation="vertical")

        if is_discrete and categories:
            ticks = sorted(categories.keys())
            cbar.set_ticks(ticks)
            cbar.set_ticklabels([categories.get(int(t), str(int(t))) for t in ticks])
        cbar.ax.tick_params(labelsize=9)

        cax.text(0.5, 1.02, "高", transform=cax.transAxes, fontsize=10, ha="center", va="bottom")
        cax.text(0.5, -0.02, "低", transform=cax.transAxes, fontsize=10, ha="center", va="top")
        cax.text(-0.9, 0.5, indicator_label, transform=cax.transAxes, fontsize=10, rotation=90, ha="center", va="center")

        north_ax = fig.add_axes((north_left, north_bottom, north_width, north_height))
        north_ax.axis("off")
        north_ax.annotate(
            "",
            xy=(0.5, 0.9),
            xytext=(0.5, 0.15),
            arrowprops=dict(arrowstyle="-|>", linewidth=2, color="black"),
        )
        north_ax.text(0.5, 0.92, "N", ha="center", va="bottom", fontsize=16, fontweight="bold")

        scale_ax = fig.add_axes((scale_left, scale_bottom, scale_width, scale_height))
        scale_ax.axis("off")
        scale_ax.set_xlim(0, 1)
        scale_ax.set_ylim(0, 1)
        scale_ax.plot([0.0, 1.0], [0.6, 0.6], linewidth=6, color="black")
        scale_ax.plot([0.0, 0.5], [0.6, 0.6], linewidth=6, color="white")
        scale_ax.text(0.0, 0.25, "0", ha="center", va="top", fontsize=10)
        scale_ax.text(0.5, 0.25, "0.05", ha="center", va="top", fontsize=10)
        scale_ax.text(1.0, 0.25, "0.1", ha="center", va="top", fontsize=10)
        scale_ax.text(1.04, 0.25, "km", ha="left", va="top", fontsize=10)

        summary_lines = [f"范围: {vmin:.2f} – {vmax:.2f}", f"平均值: {vmean:.2f}"]
        if pix_area_m2 and pix_area_m2 > 0:
            total_area_ha = pix_area_m2 * np.count_nonzero(valid) / 10000.0
            summary_lines.append(f"有效面积: {total_area_ha:.2f} ha")

        fig.text(summary_x, summary_y, "\n".join(summary_lines), fontsize=8.5, va="bottom", ha="left")

        root, ext = os.path.splitext(output_path)
        ext_l = (ext or "").lower()

        # Main output (compat): always png.
        png_path = root + ".png"
        fig.savefig(png_path, dpi=dpi, bbox_inches="tight", pad_inches=0.03, format="png")

        # Optional pdf output.
        if ext_l == ".pdf":
            try:
                pdf_path = root + ".pdf"
                fig.savefig(pdf_path, dpi=dpi, bbox_inches="tight", pad_inches=0.03, format="pdf")
            except Exception:
                pass
    finally:
        plt.close(fig)


__all__ = ["render_thematic_figure"]
