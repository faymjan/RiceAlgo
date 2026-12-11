import os
from datetime import datetime
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Image, Table, TableStyle, PageBreak
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib import colors
import logging

logger = logging.getLogger("nyygfx")

# 获取当前文件(reporting.py)所在的根目录
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _register_fonts():
    """注册自定义字体以支持中文，严格使用 resources/fonts 路径"""
    font_dir = os.path.join(BASE_DIR, 'resources', 'fonts')

    # 优先使用截图中的字体
    target_fonts = [
        ('CustomFont', 'ShanHaiJiGuSongKe-JianFan-2.ttf'),
        ('CustomFont', 'leminaipao.ttf')
    ]

    font_registered = False
    for font_name, file_name in target_fonts:
        font_path = os.path.join(font_dir, file_name)
        if os.path.exists(font_path):
            try:
                pdfmetrics.registerFont(TTFont(font_name, font_path))
                font_registered = True
                logger.info(f"成功注册报表字体: {font_path}")
                return font_name
            except Exception as e:
                logger.warning(f"字体注册失败 {font_path}: {e}")

    if not font_registered:
        try:
            # 防崩底线
            pdfmetrics.registerFont(TTFont('CustomFont', 'simhei.ttf'))
            return 'CustomFont'
        except Exception:
            pass

    try:
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont

        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        return 'STSong-Light'
    except Exception:
        return 'Helvetica'


def _safe_float(val, precision=2, default="N/A"):
    if val is None or (isinstance(val, float) and val != val):
        return default
    try:
        return f"{float(val):.{precision}f}"
    except Exception:
        return default


def _safe_float_value(val):
    try:
        f = float(val)
        if f != f or f in (float('inf'), float('-inf')):
            return None
        return f
    except Exception:
        return None


def generate_analysis_report(result: dict, stats: dict, output_dir: str):
    """生成对齐多光谱格式的高级别智能施肥处方分析报告"""
    pdf_path = os.path.join(output_dir, 'analysis_report_rgb.pdf')

    stats = stats or {}
    task_id = os.path.basename(output_dir)
    gen_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    area_ha = _safe_float(stats.get('algorithm_reported_area_ha', stats.get('total_area_ha')), 2)
    area_definition = str(stats.get('area_definition', 'UNRESOLVED'))
    area_consistency_status = str(stats.get('area_consistency_status', 'REVIEW_REQUIRED'))
    fert_mean_mu = _safe_float(stats.get('mean_rate_kg_per_mu', stats.get('average_rate_kg_per_mu')), 2)
    fert_min_mu = _safe_float(stats.get('min_rate_kg_per_mu'), 2)
    fert_max_mu = _safe_float(stats.get('max_rate_kg_per_mu'), 2)
    total_fert = _safe_float(stats.get('total_fertilizer_mass_area_weighted_kg'), 1)

    nni_mean = _safe_float(stats.get('nni_mean'), 2)
    nni_min = _safe_float(stats.get('nni_min'), 2)
    nni_max = _safe_float(stats.get('nni_max'), 2)

    font_name = _register_fonts()
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(name='ReportTitle', fontName=font_name, fontSize=18, leading=22, alignment=TA_CENTER,
                                 spaceAfter=20)
    h1_style = ParagraphStyle(name='Heading1', fontName=font_name, fontSize=14, leading=18,
                              textColor=colors.HexColor('#2c3e50'), spaceBefore=15, spaceAfter=10)
    h2_style = ParagraphStyle(name='Heading2', fontName=font_name, fontSize=12, leading=16,
                              textColor=colors.HexColor('#34495e'), spaceBefore=10, spaceAfter=6)
    body_style = ParagraphStyle(name='BodyText', fontName=font_name, fontSize=10.5, leading=18, alignment=TA_JUSTIFY,
                                firstLineIndent=21, spaceAfter=8)

    doc = SimpleDocTemplate(pdf_path, pagesize=A4, rightMargin=2 * cm, leftMargin=2 * cm, topMargin=2 * cm,
                            bottomMargin=2 * cm)
    elements = []

    # --- 封面与基础信息 ---
    elements.append(Paragraph("水稻智能施肥处方分析报告 (RGB)", title_style))
    meta_data = [
        [Paragraph(f"<b>生成时间:</b> {gen_time}", body_style), Paragraph(f"<b>任务编号:</b> {task_id}", body_style)],
        [Paragraph(f"<b>作物类型:</b> 水稻", body_style), Paragraph(f"<b>总面积:</b> {area_ha} ha", body_style)]
    ]
    meta_table = Table(meta_data, colWidths=[8 * cm, 8 * cm])
    meta_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8f9fa')), ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
    ]))
    elements.append(meta_table)
    elements.append(Spacer(1, 15))

    # --- 一、总体情况 ---
    elements.append(Paragraph("一、施肥处方总体情况", h1_style))
    algo_desc = "本次分析基于无人机 RGB 影像，利用植被超绿指数 (ExG) 提取有效作物区域，并通过多项式模型反演地上部生物量 (AGB) 及植株全氮含量 (PNC)，进而计算出氮素营养指数 (NNI)。"
    elements.append(Paragraph(algo_desc, body_style))
    summary_text = f"处方施肥量范围为 <b>{fert_min_mu} - {fert_max_mu} 公斤商品肥/亩</b>，平均施肥量约为 <b>{fert_mean_mu} 公斤商品肥/亩</b>。这些数值表示肥料产品质量，不是纯氮质量。面积加权的建议施肥总量约 <b>{total_fert} kg 商品肥料</b>。下图展示了本次智能处方的空间分布。"
    elements.append(Paragraph(summary_text, body_style))
    if str(stats.get('dose_control_mode') or 'AUTO').upper() == 'USER_RANGE':
        elements.append(Paragraph(
            '本结果采用用户约束的最终商品肥执行量范围；用户约束不改变算法生成的空间长势分区与强弱排序。',
            body_style,
        ))
    elements.append(Paragraph(
        f"报告面积定义：<b>{area_definition}</b>；一致性状态：<b>{area_consistency_status}</b>。自动 RGB 有效像元边界不等同于人工田块边界。",
        body_style,
    ))

    # --- 二、施肥等级与占比 ---
    elements.append(Paragraph("二、施肥等级与面积占比", h1_style))
    fert_img_path = os.path.join(output_dir, 'fertilizer_thematic_rgb.png')
    if not os.path.exists(fert_img_path):
        fert_img_path = os.path.join(output_dir, 'prescription_preview_rgb.png')
    if os.path.exists(fert_img_path):
        try:
            img = Image(fert_img_path)
            img._restrictSize(16 * cm, 10 * cm)
            elements.append(img)
            elements.append(Spacer(1, 10))
        except Exception:
            pass

    plan = stats.get('fertilizer_plan', {})
    if plan:
        fert_min_val = _safe_float_value(stats.get('min_rate_kg_per_mu'))
        fert_max_val = _safe_float_value(stats.get('max_rate_kg_per_mu'))
        fert_mean_val = _safe_float_value(stats.get('mean_rate_kg_per_mu'))
        for key, details in plan.items():
            lvl_name = details.get('label', key)
            amt = _safe_float(details.get('amount'), 1)
            pct = _safe_float(details.get('percent'), 1)
            amt_val = _safe_float_value(details.get('amount'))
            lvl_text = f"<b>{lvl_name}:</b> 推荐施肥量 <b>{amt} 公斤商品肥/亩</b>，占有效处方面积 <b>{pct}%</b>。 "
            if (amt_val is not None and fert_min_val is not None and fert_mean_val is not None
                    and amt_val == fert_min_val and amt_val < fert_mean_val):
                lvl_text += "对应长势较好的区域，已减少施肥防倒伏。"
            elif (amt_val is not None and fert_max_val is not None and fert_mean_val is not None
                    and amt_val == fert_max_val and amt_val > fert_mean_val):
                lvl_text += "对应长势偏弱的区域，已增加追肥弥补产量。"
            else:
                lvl_text += "代表正常生长区域，建议按推荐基准量常规施用。"
            elements.append(Paragraph(lvl_text, body_style))
    else:
        elements.append(Paragraph("当前采用了连续无级处方图，无离散等级统计。", body_style))

    # --- 三、营养诊断 ---
    elements.append(Paragraph("三、氮素营养诊断与空间分布", h1_style))
    elements.append(Paragraph("(一) AGB 植被生长情况", h2_style))
    agb_stats = stats.get('index_stats', {}).get('agb', {})
    agb_mean = _safe_float(agb_stats.get('mean'), 2)
    elements.append(Paragraph(
        f"本田块 AGB (地上部生物量) 平均值为 <b>{agb_mean}</b>。高值区长势强，低值区可能存在长势不良或积水缺肥等问题。",
        body_style))

    elements.append(Paragraph("(二) NNI 氮营养状况分析", h2_style))
    elements.append(Paragraph(
        f"本田块 NNI (氮营养指数) 范围为 <b>{nni_min} - {nni_max}</b>，平均值约 <b>{nni_mean}</b>。建议将 NNI 明显小于 1 且 AGB 偏低的区域作为田间核查重点。",
        body_style))

    # --- 四、聚类分区 ---
    elements.append(Paragraph("四、PNC 聚类与管理分区", h1_style))
    elements.append(Paragraph(
        "基于植株全氮含量 (PNC) 指标，算法对田块进行了聚类。低 PNC 区对应氮素供给不足；高 PNC 区反映植株氮素富集。该分区可辅助实现“缺处多施、富处少施”。",
        body_style))

    # --- 五、附录参数 ---
    elements.append(PageBreak())
    elements.append(Paragraph("五、施肥实施建议与数据附录", h1_style))

    appendix_data = [
        ['配置项', '参数值'],
        ['基准施氮量 (Ns)', f"{_safe_float(stats.get('Ns'))} kg N/ha（纯氮）"],
        ['移栽后天数 (DAT)', f"{stats.get('DAT', 'N/A')} 天"],
        ['水稻品种 / 区域模型', str(stats.get('crop_variety', 'general')).upper()],
        ['目标肥料类型', str(stats.get('fertilizer_type', 'urea')).upper()],
        ['特征提取模式 (x_mode)', str(stats.get('x_mode', 'r-b'))],
        ['PNC 缩放系数 (pnc_scale)', str(stats.get('pnc_scale', '10.0'))],
        ['处方数值口径', '商品肥料产品质量 / 面积'],
        ['处方响应单位', str(stats.get('prescription_unit', 'kg/mu'))],
        ['产品量换算来源', str(stats.get('conversion_source', 'UNRESOLVED'))],
        ['科学验证状态', str(stats.get('scientific_validation_status', 'LIMITED'))],
    ]
    app_table = Table(appendix_data, colWidths=[6 * cm, 10 * cm])
    app_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c3e50')), ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, -1), font_name), ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey), ('PADDING', (0, 0), (-1, -1), 6),
    ]))
    elements.append(app_table)

    # --- 附录专题图集 ---
    thematic_maps = [
        ('附图 1: AGB (地上部生物量) 专题图', 'agb_thematic_rgb.png'),
        ('附图 2: PNC (植株含氮量) 专题图', 'pnc_thematic_rgb.png'),
        ('附图 3: NNI (氮营养指数) 专题图', 'nni_thematic_rgb.png'),
        ('附图 4: 聚类分区图', 'cluster_thematic_rgb.png'),
    ]
    for title, img_name in thematic_maps:
        img_path = os.path.join(output_dir, img_name)
        if os.path.exists(img_path):
            elements.append(Spacer(1, 20))
            elements.append(Paragraph(title, h2_style))
            try:
                img = Image(img_path)
                img._restrictSize(14 * cm, 10 * cm)
                elements.append(img)
            except Exception as e:
                logger.warning(f"无法将图片 {img_name} 插入 PDF: {e}")

    doc.build(elements)
    return {'status': 'success', 'pdf_path': pdf_path}
