import logging
import os

import matplotlib
import matplotlib.pyplot
import numpy as np
from matplotlib.colors import Normalize
from matplotlib.patches import Rectangle

from config import APP_LOGGER_NAMESPACE

APP_LOGGER = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('reporting')


def render_thematic_figure(
    data: np.ndarray,
    mask: np.ndarray | None,
    pix_area_m2: float | None,
    title: str,
    unit: str,
    cmap: str,
    output_path: str,
    is_discrete: bool = False,
    categories: dict[int, str] | None = None,
    bins: int = 5,
    force_format: str | None = None,
    meters_per_pixel: float | None = None,
    discrete_bounds: list[float] | None = None,
):
    """Render thematic figure for report/export outputs."""
    try:
        arr = np.asarray(data)
        if arr.ndim != 2:
            raise ValueError("render_thematic_figure 仅支持 2D 数组")

        valid = np.isfinite(arr) if mask is None else (mask.astype(bool) & np.isfinite(arr))
        if not valid.any():
            return

        vals = arr[valid].astype(float)
        _f = np.isfinite(vals)
        if not _f.any():
            return
        vmin = float(np.min(vals[_f]))
        vmax = float(np.max(vals[_f]))
        vmean = float(np.mean(vals[_f]))

        a4_w_in, a4_h_in = 8.3, 11.7
        scale = 0.6
        dpi = 300
        fig = matplotlib.pyplot.figure(figsize=(a4_w_in * scale, a4_h_in * scale), dpi=dpi)
        fig.patch.set_facecolor("white")
        fig.add_artist(
            Rectangle(
                (0.03, 0.03), 0.94, 0.94,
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

        fig.text(
            0.5, 0.94, top_line,
            ha="center", va="center",
            fontsize=18,
            fontweight="bold",
        )
        if bottom_line:
            fig.text(
                0.5, 0.91, bottom_line,
                ha="center", va="center",
                fontsize=12,
            )

        indicator_label = main_title.split("图")[0] if "图" in main_title else main_title
        if unit:
            indicator_label = f"{indicator_label}（{unit}）"

        left_inner = 0.03
        right_inner = 0.97
        top_inner = 0.90
        bottom_inner = 0.03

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

        discrete_tick_values = None
        if is_discrete and discrete_bounds and len(discrete_bounds) >= 2:
            from matplotlib.colors import BoundaryNorm
            bounds_arr = np.asarray(discrete_bounds, dtype=float)
            cmap_obj = matplotlib.pyplot.get_cmap(cmap, max(1, len(bounds_arr) - 1))
            norm = BoundaryNorm(bounds_arr, cmap_obj.N, clip=True)
            im = main_ax.imshow(data_show, cmap=cmap_obj, norm=norm, interpolation="nearest")
            discrete_tick_values = [(bounds_arr[i] + bounds_arr[i + 1]) / 2.0 for i in range(len(bounds_arr) - 1)]
        elif is_discrete:
            im = main_ax.imshow(data_show, cmap=cmap, interpolation="nearest")
        else:
            im = main_ax.imshow(
                data_show,
                cmap=cmap,
                norm=Normalize(vmin=vmin, vmax=vmax),
                interpolation="bicubic",
            )

        main_ax.set_xticks([])
        main_ax.set_yticks([])
        for spine in main_ax.spines.values():
            spine.set_visible(True)
            spine.set_linewidth(1.1)
            spine.set_edgecolor("black")

        cax = fig.add_axes((cbar_left, cbar_bottom, cbar_width, cbar_height))
        cbar = fig.colorbar(im, cax=cax, orientation="vertical")

        if is_discrete and categories:
            ticks = discrete_tick_values or sorted(categories.keys())
            cbar.set_ticks(ticks)
            if discrete_tick_values:
                cbar.set_ticklabels([categories.get(i, str(i)) for i in range(len(discrete_tick_values))])
            else:
                cbar.set_ticklabels([categories.get(int(t), str(int(t))) for t in ticks])
        cbar.ax.tick_params(labelsize=9)

        cax.text(0.5, 1.02, "高", transform=cax.transAxes, fontsize=10, ha="center", va="bottom")
        cax.text(0.5, -0.02, "低", transform=cax.transAxes, fontsize=10, ha="center", va="top")
        cax.text(-0.9, 0.5, indicator_label, transform=cax.transAxes, fontsize=10, rotation=90, ha="center", va="center")

        scale_ax = fig.add_axes((scale_left, scale_bottom, scale_width, scale_height))
        scale_ax.axis("off")
        scale_ax.set_xlim(0, 1)
        scale_ax.set_ylim(0, 1)

        def _nice_scale_length_m(target_m: float) -> float:
            if target_m <= 0 or not np.isfinite(target_m):
                return 100.0
            candidates = []
            for n in range(-1, 6):
                base = 10 ** n
                for k in (1, 2, 5):
                    candidates.append(k * base)
            le = [c for c in candidates if c <= target_m]
            return max(le) if le else min(candidates)

        if meters_per_pixel is not None and np.isfinite(meters_per_pixel) and meters_per_pixel > 0:
            try:
                map_px_w = float(arr.shape[1])
                ground_w_m = map_px_w * float(meters_per_pixel)
                target = ground_w_m * 0.25
                full_m = float(_nice_scale_length_m(target))
                half_m = full_m / 2.0

                scale_ax.plot([0.0, 1.0], [0.6, 0.6], linewidth=6, color="black")
                scale_ax.plot([0.0, 0.5], [0.6, 0.6], linewidth=6, color="white")

                def _fmt_dist(m: float) -> str:
                    if m >= 1000:
                        return f"{m/1000.0:g}"
                    return f"{m:g}"

                def _unit(m: float) -> str:
                    return "km" if m >= 1000 else "m"

                scale_ax.text(0.0, 0.25, "0", ha="center", va="top", fontsize=10)
                scale_ax.text(0.5, 0.25, _fmt_dist(half_m if half_m >= 1000 else half_m), ha="center", va="top", fontsize=10)
                scale_ax.text(1.0, 0.25, _fmt_dist(full_m), ha="center", va="top", fontsize=10)
                scale_ax.text(1.04, 0.25, _unit(full_m), ha="left", va="top", fontsize=10)
            except Exception:
                scale_ax.plot([0.0, 1.0], [0.6, 0.6], linewidth=6, color="black")
                scale_ax.plot([0.0, 0.5], [0.6, 0.6], linewidth=6, color="white")
                scale_ax.text(0.0, 0.25, "0", ha="center", va="top", fontsize=10)
                scale_ax.text(0.5, 0.25, "0.05", ha="center", va="top", fontsize=10)
                scale_ax.text(1.0, 0.25, "0.1", ha="center", va="top", fontsize=10)
                scale_ax.text(1.04, 0.25, "km", ha="left", va="top", fontsize=10)
        else:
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

        root, ext = os.path.splitext(str(output_path))
        ext_l = (ext or '').lower()

        fmt = 'png'
        if force_format and str(force_format).lower() == 'pdf':
            fmt = 'pdf'
        else:
            if not ext_l or ext_l != '.png':
                output_path = root + '.png'

        try:
            fig.savefig(str(output_path), dpi=dpi, bbox_inches="tight", pad_inches=0.03, format=fmt)
        finally:
            matplotlib.pyplot.close(fig)

        if fmt == 'png':
            try:
                from PIL import Image as PILImage
                with PILImage.open(str(output_path)) as img:
                    if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                        img_rgba = img.convert("RGBA")
                        bg = PILImage.new("RGB", img_rgba.size, (255, 255, 255))
                        bg.paste(img_rgba, mask=img_rgba.split()[3])
                        bg.save(str(output_path), "PNG")
            except Exception as e:
                APP_LOGGER.warning('PNG 去透明度拯救计划失败: %s', e)

    except Exception as e:
        APP_LOGGER.exception('render_thematic_figure 失败: %s', e)

