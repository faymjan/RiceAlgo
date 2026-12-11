import logging
import numpy as np

logger = logging.getLogger("nyygfx")

# ------------------- RGB 归一化/指数 -------------------

def normalize_bands(*bands, epsilon=1e-8):
    total = np.sum(bands, axis=0) + epsilon
    return tuple(band / total for band in bands)


def compute_vegetation_indices(
    red: np.ndarray,
    green: np.ndarray,
    blue: np.ndarray,
    eps: float = 1e-6
) -> dict[str, np.ndarray]:
    """计算多种植被指数，供高级诊断和特征分析使用。"""
    red_f = np.asarray(red, dtype="float32")
    green_f = np.asarray(green, dtype="float32")
    blue_f = np.asarray(blue, dtype="float32")

    # 归一化处理
    r_norm, g_norm, b_norm = normalize_bands(red_f, green_f, blue_f, epsilon=eps)

    # 1. 超绿指数 (ExG)
    exg = 2.0 * g_norm - r_norm - b_norm

    # 2. 可视大气阻抗植被指数 (VARI)
    # 公式: (G - R) / (G + R - B)
    # 使用归一化值计算在数学上完全等价，且能天然避免极端 DN 值导致的溢出
    denom = g_norm + r_norm - b_norm
    with np.errstate(divide="ignore", invalid="ignore"):
        vari = (g_norm - r_norm) / (denom + eps)

    # 清理非有限值（NaN或Inf）
    vari = np.where(np.isfinite(vari), vari, np.nan).astype("float32")

    return {"exg": exg.astype("float32"), "vari": vari}


# ------------------- 核心 RGB 公式链 -------------------

def compute_rgb_chain(
    red: np.ndarray,
    green: np.ndarray,
    blue: np.ndarray,
    eps: float = 1e-6,
    *,
    x_mode: str = "rb",
    pnc_scale: float = 10.0,  # 全项目统一默认值，与 compute_rgb_full_chain 保持一致
    veg_index_mode: str = "exg",  # <-- 新增：接收从 Service 传来的参数
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:

    red_f = np.asarray(red, dtype="float32")
    green_f = np.asarray(green, dtype="float32")
    blue_f = np.asarray(blue, dtype="float32")
    r_norm, g_norm, b_norm = normalize_bands(red_f, green_f, blue_f, epsilon=eps)

    # --- 提取 AGB 指标 ---
    x_mode_l = (x_mode or "rb").lower()
    if x_mode_l in {"rb", "r-b"}:
        x_index = r_norm - b_norm
    elif x_mode_l in {"gr", "g-r", "grvi"}:
        x_index = g_norm - r_norm
    else:
        raise ValueError(f"未知 x_mode: {x_mode}")

    # AGB 反演。Shu et al. (2022), Table 2 的该回归式输出单位为 g/m²。
    agb = 705.61 * (x_index ** 2) - 3450.2 * x_index + 1364.8
    agb = np.clip(agb.astype("float32"), 0.0, 15000.0)

    # --- 提取 PNC 驱动指数 ---
    veg_index_mode_l = (veg_index_mode or "exg").lower()
    if veg_index_mode_l == "vari":
        denom = g_norm + r_norm - b_norm
        with np.errstate(divide="ignore", invalid="ignore"):
            base_index = (g_norm - r_norm) / (denom + eps)
    else:
        # 默认回退到 ExG
        base_index = 2.0 * g_norm - r_norm - b_norm

    # PNC 反演 (目前统一复用此经验系数，若 VARI 偏差大可后续单独标定系数)
    pnc = 0.447 * (base_index ** 2) - 0.0954 * base_index + 0.1401
    pnc = np.clip(pnc.astype("float32"), 0.0, 5.0)

    # --- 后续 NNI 与 Nc 逻辑保持不变 ---
    # AGB 单位 g/m² → t/ha（1 g/m² = 0.01 t/ha；Nc 稀释曲线要求 W 为 t/ha）
    agb_t_ha = agb * 0.01
    valid_agb = agb_t_ha > eps
    nc = np.full_like(agb_t_ha, np.nan, dtype=np.float32)
    with np.errstate(divide="ignore", invalid="ignore"):
        np.power(agb_t_ha, -0.31, out=nc, where=valid_agb)
        nc *= 3.57
    nc = np.where(nc > eps, nc, np.nan).astype("float32")

    try:
        pnc_scale_f = float(pnc_scale)
        if not np.isfinite(pnc_scale_f) or pnc_scale_f <= 0:
            pnc_scale_f = 10.0
    except Exception:
        pnc_scale_f = 10.0

    with np.errstate(divide="ignore", invalid="ignore"):
        nni = (pnc * pnc_scale_f) / nc
    nni = np.clip(nni.astype("float32"), 0.0, 2.0)

    return agb, pnc, nc, nni


def compute_nr_from_nni(
    nni: np.ndarray,
    Ns: float,
    DAT: float,
    eps: float = 1e-6,
    crop_variety: str = "general",
    *args,
    **kwargs,
) -> np.ndarray:
    """根据 NNI 计算氮需求 Nr (kg N/ha)，支持不同水稻品种的动态系数。

    Backward-compat:
    - Older callers/tests may monkeypatch this function with a lambda that only accepts (nni, Ns, DAT).
      Adding *args/**kwargs here keeps our public signature tolerant when called with extra params.
    """
    # Accept crop_variety from legacy kwargs if provided.
    if 'crop_variety' in kwargs and kwargs.get('crop_variety') is not None:
        crop_variety = str(kwargs.get('crop_variety') or crop_variety)
    if args:
        # Allow passing crop_variety as an extra positional argument.
        try:
            crop_variety = str(args[0] or crop_variety)
        except Exception:
            pass
    crop_variety = str(crop_variety or 'general').strip().lower()

    nni_f = np.asarray(nni, dtype="float32")
    nni_clamped = np.clip(nni_f, 0.0, 2.0)

    variety_coeffs: dict[str, tuple[float, float]] = {
        "general": (9.82, 82.39),
        "indica": (10.5, 85.0),
        "japonica": (8.9, 75.0),
    }
    slope, intercept = variety_coeffs.get(crop_variety, variety_coeffs["general"])
    factor = slope * float(DAT) - intercept

    with np.errstate(invalid="ignore"):
        nr = float(Ns) + factor * (1.0 - nni_clamped)
    nr = np.clip(nr.astype("float32"), 0.0, None)
    nr[~np.isfinite(nni_f)] = np.nan
    return nr


# 【修改前】 def is_valid_nni_for_nr(nni: np.ndarray, min_span: float = 1e-3) -> tuple[bool, str | None]:
# 【修改后】 把 min_span 降低到 1e-5，允许极微弱的特征变化也能往下走
def is_valid_nni_for_nr(nni: np.ndarray, min_span: float = 1e-5) -> tuple[bool, str | None]:
    """检查 NNI 是否具备有效变幅用于 Nr 计算。"""
    arr = np.asarray(nni, dtype="float32")
    mask = np.isfinite(arr)
    if not mask.any():
        return False, "NNI 全为无效值"
    vmin = float(np.nanmin(arr[mask])); vmax = float(np.nanmax(arr[mask]))
    if vmax - vmin < min_span:
        return False, f"NNI 变幅过小 ({vmax - vmin:.6f})"
    return True, None


def compute_rgb_full_chain(
    red: np.ndarray, green: np.ndarray, blue: np.ndarray,
    Ns: float, DAT: float, eps: float = 1e-6,
    *, x_mode: str = "rb", pnc_scale: float = 10.0,  # 全项目统一默认值
    veg_index_mode: str = "exg",  # <-- 新增
    crop_variety: str = "general",
) -> dict[str, np.ndarray]:
    """便捷调用：从 RGB 直接得到 agb/pnc/nc/nni/nr。"""
    agb, pnc, nc, nni = compute_rgb_chain(
        red, green, blue, eps=eps,
        x_mode=x_mode, pnc_scale=pnc_scale, veg_index_mode=veg_index_mode
    )
    nr = compute_nr_from_nni(nni, Ns=Ns, DAT=DAT, crop_variety=crop_variety, eps=eps)
    return {"agb": agb, "pnc": pnc, "nc": nc, "nni": nni, "nr": nr}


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
):
    """
    渲染专题图并保存为文件（支持离散/连续数据）

    参数:
      data: 像素值数组
      mask: 可选的掩膜数组，指示有效像素
      pix_area_m2: 像素面积（用于计算总和/平均时）
      title: 图表标题
      unit: 单位说明
      cmap: 颜色映射
      output_path: 输出文件路径
      is_discrete: 是否为离散类别数据
      categories: 类别字典（仅在 is_discrete=True 时有效）
      bins: 连续数据的分箱数（仅在 is_discrete=False 时有效）

    返回:
      无
    """
    import matplotlib.pyplot as plt
    from matplotlib.colors import Normalize

    # 1. 准备数据
    if mask is not None:
        data = np.where(mask > 0, data, np.nan)  # 应用掩膜

    # 2. 创建图形和轴
    fig, ax = plt.subplots(figsize=(10, 8))

    # 3. 渲染数据
    if is_discrete and categories is not None:
        # 离散数据：使用自定义类别和颜色
        norm = Normalize(vmin=min(categories.keys()), vmax=max(categories.keys()) + 1)
        cmap = plt.get_cmap(cmap, len(categories))
        img = ax.imshow(data, cmap=cmap, norm=norm)
        # 添加类别标签
        for k, v in categories.items():
            ax.text(0.5, k + 0.5, v, ha='center', va='center', transform=ax.transAxes)
    else:
        # 连续数据：自动分箱
        if bins <= 1:
            bins = 5  # 默认分箱数
        img = ax.imshow(data, cmap=cmap, aspect='auto')
        # 添加颜色条
        cbar = fig.colorbar(img, ax=ax, orientation='vertical', pad=0.02)
        cbar.set_label(unit)

    # 4. 图表美化
    ax.set_title(title)
    ax.set_xticks([])
    ax.set_yticks([])

    # 5. 保存图像
    try:
        import os
        root, ext = os.path.splitext(output_path)
        if not root:
            root = output_path
        # 统一输出 PNG，若输入已是 .png 则复用原路径
        if ext.lower() != '.png':
            output_path = root + '.png'
        fmt = 'png'

        try:
            fig.savefig(output_path, dpi=300, bbox_inches="tight", pad_inches=0.03, format=fmt)
        finally:
            plt.close(fig)
    except Exception:
        logger.exception("render_thematic_figure 失败")


def rgb_diagnosis(
    red: np.ndarray,
    green: np.ndarray,
    blue: np.ndarray,
    *,
    Ns: float = 100.0,
    DAT: float = 30.0,
    pnc_scale: float = 10.0,
    veg_index_mode: str = "exg",
    crop_variety: str = "general",
) -> dict:
    """RGB 诊断主函数：统一返回标准化结构。"""
    base_response = {
        "code": 500,
        "message": "RGB 算法执行失败",
        "data": {
            "health_status": None,
            "recommended_amount": 0.0,
            "confidence_score": None,
            "raw_features": None,
        },
    }

    try:
        if red is None or green is None or blue is None:
            return {
                "code": 400,
                "message": "Error: 缺少 RGB 波段参数",
                "data": {
                    "health_status": None,
                    "recommended_amount": 0.0,
                    "confidence_score": None,
                    "raw_features": None,
                },
            }

        red_f = np.asarray(red, dtype="float32")
        green_f = np.asarray(green, dtype="float32")
        blue_f = np.asarray(blue, dtype="float32")
        if red_f.shape != green_f.shape or red_f.shape != blue_f.shape:
            return {
                "code": 400,
                "message": "Error: RGB 波段尺寸不一致",
                "data": {
                    "health_status": None,
                    "recommended_amount": 0.0,
                    "confidence_score": None,
                    "raw_features": None,
                },
            }

        agb, pnc, nc, nni = compute_rgb_chain(red_f, green_f, blue_f, pnc_scale=pnc_scale, veg_index_mode=veg_index_mode)
        nr = compute_nr_from_nni(nni, Ns=Ns, DAT=DAT, crop_variety=crop_variety)
        indices = compute_vegetation_indices(red_f, green_f, blue_f)

        valid_mask = np.isfinite(nr)
        if not valid_mask.any():
            return {
                "code": 400,
                "message": "Error: 影像数据无效，无法完成诊断",
                "data": {
                    "health_status": None,
                    "recommended_amount": 0.0,
                    "confidence_score": 0.0,
                    "raw_features": None,
                },
            }

        recommended_amount = float(np.nanmean(nr[valid_mask]))
        nni_mean = float(np.nanmean(nni[np.isfinite(nni)]))
        if nni_mean >= 1.05:
            health_status = "健康"
        elif nni_mean >= 0.9:
            health_status = "轻度缺氮"
        else:
            health_status = "重度缺肥"

        confidence_score = float(np.clip(valid_mask.mean(), 0.0, 1.0))
        raw_features = {
            "r_mean": float(np.nanmean(red_f)),
            "g_mean": float(np.nanmean(green_f)),
            "b_mean": float(np.nanmean(blue_f)),
            "nni_mean": nni_mean,
            "exg_mean": float(np.nanmean(indices["exg"])) if np.isfinite(indices["exg"]).any() else None,
            "vari_mean": float(np.nanmean(indices["vari"])) if np.isfinite(indices["vari"]).any() else None,
            "veg_index_mode": veg_index_mode,
        }

        return {
            "code": 200,
            "message": "RGB 诊断计算完成",
            "data": {
                "health_status": health_status,
                "recommended_amount": round(recommended_amount, 2),
                "confidence_score": round(confidence_score, 2),
                "raw_features": raw_features,
            },
        }
    except Exception as exc:
        base_response["message"] = f"RGB 算法执行失败: {exc}"
        return base_response
