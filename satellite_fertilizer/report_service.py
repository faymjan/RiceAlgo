from __future__ import annotations

import datetime
import os
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY


_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_FALLBACK_FONT = 'Helvetica'
_FONT_CANDIDATES = [
    ('Project_SimHei', os.path.join(_BASE_DIR, 'resources', 'fonts', 'leminaipao.ttf')),
    ('SourceHanSansCN', os.path.join(_BASE_DIR, 'resources', 'fonts', 'ShanHaiJiGuSongKe-JianFan-2.ttf')),
    ('Win_SimHei', 'C:/Windows/Fonts/simhei.ttf'),
    ('Win_YaHei', 'C:/Windows/Fonts/msyh.ttf'),
    ('Linux_WQY', '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc'),
    ('Linux_Noto', '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
]


_REPORT_FONT_IN_USE: str | None = None


def _ensure_report_font() -> str:
    global _REPORT_FONT_IN_USE
    if _REPORT_FONT_IN_USE:
        return _REPORT_FONT_IN_USE
    for font_name, font_path in _FONT_CANDIDATES:
        if not os.path.exists(font_path):
            continue
        try:
            pdfmetrics.registerFont(TTFont(font_name, font_path))
            _REPORT_FONT_IN_USE = font_name
            return _REPORT_FONT_IN_USE
        except Exception:
            continue
    _REPORT_FONT_IN_USE = _FALLBACK_FONT
    return _REPORT_FONT_IN_USE


def _build_styles(font_name: str) -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        'Title': ParagraphStyle(
            'ReportTitle', parent=base['Title'], fontName=font_name,
            fontSize=18, leading=24, alignment=TA_CENTER, spaceAfter=12,
        ),
        'Meta': ParagraphStyle(
            'ReportMeta', parent=base['Normal'], fontName=font_name,
            fontSize=10.5, leading=16, firstLineIndent=0, spaceAfter=2,
        ),
        'Body': ParagraphStyle(
            'ReportBody', parent=base['BodyText'], fontName=font_name,
            fontSize=11, leading=18, firstLineIndent=0, alignment=TA_JUSTIFY, spaceAfter=4,
        ),
    }


def _fmt_num(value: Any, precision: int = 2) -> str:
    try:
        return f'{float(value):.{int(precision)}f}'
    except Exception:
        return '--'


def _pick(source: dict[str, Any] | None, *keys: str, default: Any = None) -> Any:
    src = source or {}
    for key in keys:
        if key in src and src[key] not in (None, ''):
            return src[key]
    return default


def generate_analysis_report_from_stats(result: dict, stats: dict, output_dir: str) -> dict[str, str]:
    """Build a lightweight analysis PDF report and return absolute/relative paths."""
    base_dir = os.getcwd()
    out_dir = output_dir or (result.get('output_dir') if isinstance(result, dict) else None) or (stats.get('output_dir') if isinstance(stats, dict) else None)
    if not out_dir:
        raise ValueError('缺少输出目录，无法生成分析报告')

    out_dir = os.path.abspath(out_dir)
    report_dir = os.path.join(out_dir, 'report')
    os.makedirs(report_dir, exist_ok=True)
    pdf_path = os.path.join(report_dir, 'analysis_report_ms.pdf')

    font_name = _ensure_report_font()
    styles = _build_styles(font_name)

    timestamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    analysis_id = os.path.basename(out_dir)
    crop = str(_pick(stats, 'crop', default='水稻'))
    total_area_ha = _fmt_num(_pick(stats, 'total_area_ha'))
    min_f = _fmt_num(_pick(stats, 'min_f', 'fert_img_min'))
    max_f = _fmt_num(_pick(stats, 'max_f', 'fert_img_max'))
    mean_f = _fmt_num(_pick(stats, 'mean_f', 'fert_img_mean'))
    weighted_kg = _fmt_num(_pick(stats, 'total_fertilizer_mass_area_weighted_kg', 'total_fertilizer_kg'))
    mode = str(_pick(result, 'mode', default='quantitative'))
    dose_control_mode = str(
        _pick(stats, 'dose_control_mode', default=_pick(result, 'dose_control_mode', default='AUTO'))
    ).upper()

    doc = SimpleDocTemplate(
        pdf_path,
        pagesize=A4,
        leftMargin=25 * mm,
        rightMargin=25 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
    )

    story: list[Any] = []
    story.append(Paragraph('水稻智能施肥处方分析报告', styles['Title']))
    story.append(Paragraph(f'生成时间：{timestamp}', styles['Meta']))
    story.append(Paragraph(f'任务编号：{analysis_id}', styles['Meta']))
    story.append(Paragraph(f'作物类型：{crop}', styles['Meta']))
    story.append(Paragraph(f'输出模式：{mode}', styles['Meta']))
    story.append(Spacer(1, 6 * mm))

    story.append(Paragraph(f'总面积：{total_area_ha} ha', styles['Body']))
    story.append(Paragraph(f'处方施肥范围：{min_f} - {max_f} kg/ha', styles['Body']))
    story.append(Paragraph(f'处方平均商品肥施用量：{mean_f} kg/亩', styles['Body']))
    if dose_control_mode == 'USER_RANGE':
        story.append(Paragraph(
            '本结果采用用户约束的最终商品肥执行量范围；用户约束不改变算法生成的空间长势分区与强弱排序。',
            styles['Body'],
        ))
    story.append(Paragraph(f'面积加权施肥总量：{weighted_kg} kg', styles['Body']))

    doc.build(story)

    if not os.path.exists(pdf_path):
        raise RuntimeError('PDF 报告生成失败，未找到输出文件')

    try:
        report_rel = os.path.relpath(pdf_path, base_dir).replace('\\', '/')
    except Exception:
        report_rel = os.path.abspath(pdf_path).replace('\\', '/')

    return {'report_path': pdf_path, 'report_rel': report_rel}

