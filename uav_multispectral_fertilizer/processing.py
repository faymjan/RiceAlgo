import logging
import numpy as np
from skimage.feature import graycomatrix, graycoprops
from sklearn.cluster import KMeans
from sklearn.exceptions import ConvergenceWarning
import warnings

logger = logging.getLogger("nyygfx")

# NEW: optional accelerators
try:
    import numexpr as ne  # type: ignore
except Exception:  # pragma: no cover
    ne = None

try:
    import scipy.ndimage as ndi  # type: ignore
except Exception:  # pragma: no cover
    ndi = None

def normalize_bands(*bands, epsilon=1e-8):
    """
    多通道归一化（常规RGB/多光谱均可）
    输入：若干波段（如red, green, blue...），形状一致
    输出：归一化后的各通道
    """
    total = np.sum(bands, axis=0) + epsilon
    normed = [band / total for band in bands]
    return tuple(normed)

def _safe_scale_to_uint8(arr):
    arr = np.nan_to_num(arr)
    finite = np.isfinite(arr)
    if not finite.any():
        return np.zeros_like(arr, dtype=np.uint8)
    vmin = float(np.min(arr[finite]))
    vmax = float(np.max(arr[finite]))
    if not np.isfinite(vmin) or not np.isfinite(vmax) or vmax - vmin <= 1e-12:
        return np.zeros_like(arr, dtype=np.uint8)
    scaled = (arr - vmin) / (vmax - vmin)
    return (scaled * 255).clip(0,255).astype(np.uint8)

# ------------------- 植被指数（论文主推） -------------------

def _ne_eval(expr: str, **local_dict):
    """Evaluate expression with numexpr if available, otherwise fall back to numpy."""
    if ne is not None:
        return ne.evaluate(expr, local_dict=local_dict)
    # Numpy fallback (limited to the expressions we use here)
    return eval(expr, {"np": np}, local_dict)


def calculate_ndre(nir, rededge):
    nir = np.asarray(nir, dtype=np.float32)
    re = np.asarray(rededge, dtype=np.float32)

    denom = _ne_eval("nir + re", nir=nir, re=re)
    mask = np.isfinite(nir) & np.isfinite(re) & (denom > 1e-6)

    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("(nir - re) / (nir + re + 1e-8)", nir=nir, re=re)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)

    # ...existing debug prints...
    import numpy as _np
    finite = _np.isfinite(out)
    finite_count = int(finite.sum())
    if finite_count > 0:
        _vals = out[finite]
        vmin = float(_np.min(_vals)); vmax = float(_np.max(_vals))
    else:
        vmin = None; vmax = None
    logger.debug("NDRE finite=%d min=%s max=%s", finite_count, vmin, vmax)

    return out


def calculate_rvi(nir, red):
    nir = np.asarray(nir, dtype=np.float32)
    red = np.asarray(red, dtype=np.float32)
    denom = _ne_eval("red + 1e-6", red=red)
    mask = np.isfinite(nir) & np.isfinite(red) & (denom > 1e-6)
    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("nir / (red + 1e-8)", nir=nir, red=red)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)

    import numpy as _np
    finite = _np.isfinite(out)
    finite_count = int(finite.sum())
    if finite_count > 0:
        _vals = out[finite]
        vmin = float(_np.min(_vals)); vmax = float(_np.max(_vals))
    else:
        vmin = None; vmax = None
    logger.debug("RVI finite=%d min=%s max=%s", finite_count, vmin, vmax)

    return out


def calculate_cire(nir, rededge, eps=1e-6):
    nir = np.asarray(nir, dtype=np.float32)
    re = np.asarray(rededge, dtype=np.float32)
    denom = _ne_eval("re + eps", re=re, eps=float(eps))
    mask = np.isfinite(nir) & np.isfinite(re) & (denom > float(eps))
    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("(nir / (re + 1e-8)) - 1.0", nir=nir, re=re)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)

    import numpy as _np
    finite = _np.isfinite(out)
    finite_count = int(finite.sum())
    if finite_count > 0:
        _vals = out[finite]
        vmin = float(_np.min(_vals)); vmax = float(_np.max(_vals))
    else:
        vmin = None; vmax = None
    logger.debug("CIRE finite=%d min=%s max=%s", finite_count, vmin, vmax)

    return out


# 保持 OSAVI 计算逻辑仅在分母>eps 时输出，其余为 NaN
def calculate_osavi(nir, red, eps=1e-6):
    nir = np.asarray(nir, dtype=np.float32)
    red = np.asarray(red, dtype=np.float32)
    denom = _ne_eval("nir + red + 0.16", nir=nir, red=red)
    mask = np.isfinite(nir) & np.isfinite(red) & (denom > float(eps))
    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("1.16 * (nir - red) / (nir + red + 0.16 + 1e-8)", nir=nir, red=red)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)
    return out

# 可自行添加更多植被指数，如EVI、GNDVI等

# ------------------- 纹理特征提取 -------------------

def fast_local_texture(band: np.ndarray, size: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """O(1) 复杂度的局部均值/方差纹理特征。

    在 3x3 微窗口下，局部方差可作为 GLCM Contrast/Variance 的高效替代。
    """
    if ndi is None:
        # Fallback: naive mean/var using convolution-like rolling; keep it simple.
        band_f = np.nan_to_num(np.asarray(band, dtype=np.float32), nan=0.0)
        # very small fallback: use uniform filter equivalent via np.pad and mean of local windows
        pad = size // 2
        p = np.pad(band_f, ((pad, pad), (pad, pad)), mode='edge')
        H, W = band_f.shape
        mean = np.empty_like(band_f)
        var = np.empty_like(band_f)
        for i in range(H):
            for j in range(W):
                w = p[i:i+size, j:j+size]
                m = float(np.mean(w))
                mean[i, j] = m
                var[i, j] = float(np.mean(w * w) - m * m)
        return mean.astype(np.float32), np.clip(var.astype(np.float32), 0.0, None)

    band_f = np.nan_to_num(np.asarray(band, dtype=np.float32), nan=0.0)
    local_mean = ndi.uniform_filter(band_f, size=size)
    local_sqr_mean = ndi.uniform_filter(band_f * band_f, size=size)
    local_var = _ne_eval("local_sqr_mean - local_mean**2", local_sqr_mean=local_sqr_mean, local_mean=local_mean)
    local_var = np.clip(local_var, 0.0, None).astype(np.float32, copy=False)
    return local_mean.astype(np.float32, copy=False), local_var


# ------------------- 主流程/特征拼接 -------------------

def assemble_feature_stack(band_dict):
    """
    输入一个dict，包含各波段和其索引名，自动生成特征堆叠（像元级）。
    band_dict: {"red":..., "green":..., "rededge":..., "nir":...}
    输出：shape = (h, w, n_features)
    """
    ndre = calculate_ndre(band_dict['nir'], band_dict['rededge'])
    rvi = calculate_rvi(band_dict['nir'], band_dict['red'])
    cire = calculate_cire(band_dict['nir'], band_dict['rededge'])
    osavi = calculate_osavi(band_dict['nir'], band_dict['red'])
    # 你可以继续拓展更多指数

    feature_stack = [ndre, rvi, cire, osavi]

    # 纹理特征（全图统计）也可合并作为全局特征输入RF
    glcm_red = extract_glcm_features(band_dict['red'])
    glcm_green = extract_glcm_features(band_dict['green'])
    glcm_re = extract_glcm_features(band_dict['rededge'])
    glcm_nir = extract_glcm_features(band_dict['nir'])
    # 可选择拓展：把所有纹理特征 repeat 填充到每个像元，或者仅做整体平均/统计建模
    # 这里只给出拼接思路
    # feature_stack.extend([np.full_like(ndre, v) for v in glcm_red + glcm_green + glcm_re + glcm_nir])

    # 组合特征（像元级：shape=(h, w, n_feature)）
    features = np.stack(feature_stack, axis=-1)
    return features

# ------------------- 聚类（分区分级） -------------------

def cluster_data(arr, n_clusters=3):
    """
    arr: 输入为二维图像（如施肥量/模型输出），聚类分级
    """
    X = arr.reshape(-1, 1)
    # 去掉 NaN
    mask = np.isfinite(X[:,0])
    X_valid = X[mask]
    if X_valid.size == 0:
        logger.debug("cluster_data 输入为空或全 NaN, 返回全零图")
        return np.zeros_like(arr, dtype=np.int32)
    unique_vals = np.unique(X_valid)
    logger.debug("cluster_data 输入 unique_count=%d sample=%s", unique_vals.size, unique_vals[:10])
    if unique_vals.size < 2:
        logger.debug("cluster_data 只有一个唯一值, 直接返回全零簇")
        return np.zeros_like(arr, dtype=np.int32)
    k = min(n_clusters, unique_vals.size)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=ConvergenceWarning)
        km = KMeans(n_clusters=k, random_state=0, n_init=10)
        try:
            km.fit(X_valid)
            centers = km.cluster_centers_.flatten()
            logger.debug("cluster_data 聚类成功 k=%d centers=%s", k, centers)
        except Exception as e:
            logger.warning("cluster_data 聚类失败: %s", e)
            return np.zeros_like(arr, dtype=np.int32)
    labels = np.zeros_like(X[:,0], dtype=np.int32) - 1
    labels[mask] = km.labels_
    return labels.reshape(arr.shape)

# ------------------- 传统经验反演（可选） -------------------
# 若后续需要与论文算法做对比、混合建模等可保留

def calculate_agb(rb_index):
    """
    经验公式反演地上部生物量 AGB（单位：g/m²）
    """
    rb = np.clip(np.asarray(rb_index, dtype=np.float32), -1.0, 1.5)
    agb = 705.61 * (rb ** 2) - 3450.2 * rb + 1364.8
    return np.clip(agb, 0.0, None).astype(np.float32)

def calculate_pnc(exg_index):
    """
    经验公式反演植株氮浓度 PNC
    """
    exg = np.asarray(exg_index, dtype="float32")
    return _ne_eval("0.447 * (exg ** 2) - 0.0954 * exg + 0.1401", exg=exg).astype(np.float32)

def calculate_nutrient_index(agb):
    """
    经验公式计算临界氮浓度 Nc（单位：g/kg）
    - agb 单位：g/m²
    - 对 agb <= 0 的位置返回 NaN
    """
    agb_t_ha = np.asarray(agb, dtype="float32") * 0.01  # g/m² → t/ha (agb / 100)

    # 避免 divide by zero
    agb_safe = np.where(agb_t_ha > 1e-6, agb_t_ha, np.nan).astype(np.float32)

    # 使用 numexpr 加速幂运算
    out = _ne_eval("3.57 * (agb_safe ** (-0.31))", agb_safe=agb_safe)
    return out.astype(np.float32)

# GLCM 3x3 窗口统计
def _glcm_4stats_3x3(window):
    """对单波段3×3窗口计算少量GLCM统计，返回[homogeneity, contrast, energy, correlation] 4维。"""
    if window.size < 9:
        return [0.0, 0.0, 0.0, 0.0]
    w = window.astype(np.float32)
    w = np.nan_to_num(w)
    wmin, wmax = np.min(w), np.max(w)
    if wmax - wmin < 1e-6:
        return [1.0, 0.0, 1.0, 1.0]  # 全同值窗口的退化情况
    # 量化到32级，减少GLCM大小
    q = ((w - wmin) / (wmax - wmin) * 31).astype(np.uint8)
    glcm = graycomatrix(q, distances=[1], angles=[0], levels=32, symmetric=True, normed=True)
    hom = float(graycoprops(glcm, 'homogeneity')[0, 0])
    con = float(graycoprops(glcm, 'contrast')[0, 0])
    ene = float(graycoprops(glcm, 'energy')[0, 0])
    cor = float(graycoprops(glcm, 'correlation')[0, 0])
    return [hom, con, ene, cor]

def compute_fusion_features_per_pixel(bands_dict):
    """向量化重构：毫秒级完成全图特征计算。

    输出维度保持为 12 维以兼容历史模型/流程：
    - 4 个指数特征：NDRE/RVI/CIRE/OSAVI
    - 8 个纹理特征：NIR_mean/NIR_var/NIR_mean(重复)/NIR_var(重复) + RED_mean/RED_var/RED_mean(重复)/RED_var(重复)

    说明：历史实现的 8 维来自 GLCM 4stats * 2band。
    这里用局部均值/方差替代，并通过重复填充保持维度不变，避免下游维度不匹配。
    """
    red = np.asarray(bands_dict['red'], dtype=np.float32)
    nir = np.asarray(bands_dict['nir'], dtype=np.float32)
    re = np.asarray(bands_dict['rededge'], dtype=np.float32)

    ndre = _ne_eval("(nir - re) / (nir + re + 1e-8)", nir=nir, re=re).astype(np.float32, copy=False)
    rvi = _ne_eval("nir / (red + 1e-8)", nir=nir, red=red).astype(np.float32, copy=False)
    cire = _ne_eval("(nir / (re + 1e-8)) - 1.0", nir=nir, re=re).astype(np.float32, copy=False)
    osavi = _ne_eval("1.16 * (nir - red) / (nir + red + 0.16 + 1e-8)", nir=nir, red=red).astype(np.float32, copy=False)

    nir_mean, nir_var = fast_local_texture(nir, size=3)
    red_mean, red_var = fast_local_texture(red, size=3)

    feats12 = np.dstack([
        ndre, rvi, cire, osavi,
        nir_mean, nir_var, nir_mean, nir_var,
        red_mean, red_var, red_mean, red_var,
    ]).astype(np.float32, copy=False)
    return feats12

import pandas as pd

def build_dataset_from_excel(spec_path, target, year2017_path, year2018_path, date_tolerance_days=3):
    """
    从Excel表格中构建训练数据集
    参数:
        spec_path: 光谱数据 Excel
        target: 预测目标列 (如 "AND", "NNI", "AGB")
        year2017_path, year2018_path: 农学参数 Excel
        date_tolerance_days: 日期匹配的容差
    返回:
        X: 特征矩阵 (numpy.ndarray)
        y: 标签 (numpy.ndarray)
    """
    # 读取光谱数据
    spec_df = pd.read_excel(spec_path)
    agr2017_df = pd.read_excel(year2017_path)
    agr2018_df = pd.read_excel(year2018_path)

    # 合并数据，这里简化处理，假设 PlotID + Date 是关键字段
    agr_df = pd.concat([agr2017_df, agr2018_df], ignore_index=True)

    # 尝试按 PlotID 和 Date 合并
    merged = pd.merge(spec_df, agr_df, on=["PlotID", "Date"], how="inner")

    if target not in merged.columns:
        raise ValueError(f"目标列 {target} 不在合并后的表格中，实际可用列: {list(merged.columns)}")

    # 构造 X 和 y
    feature_cols = [c for c in merged.columns if c not in ["Year", "PlotID", "Date", target]]
    X = merged[feature_cols].to_numpy(dtype=np.float32)
    y = merged[target].to_numpy(dtype=np.float32)

    logger.info("从Excel构建数据集: 特征维度 %s, 标签维度 %s", X.shape, y.shape)
    return X, y


def build_dataset(tif_path, feature_mode="indices", sample_max=1000, row_step=5, col_step=5):
    """
    从遥感影像构建数据集（示例简化版）
    参数:
        tif_path: 多光谱影像路径
        feature_mode: 特征模式 (indices/texture等)
        sample_max: 最大样本数
        row_step, col_step: 采样步长
    返回:
        X: 特征矩阵
        y: 标签 (这里只返回空数组，需要与田间实测数据结合)
    """
    import rasterio

    with rasterio.open(tif_path) as src:
        bands = src.read()  # shape: (C, H, W)

    # 简单做法：按像元提取光谱作为特征
    C, H, W = bands.shape
    pixels = bands.reshape(C, -1).T  # (H*W, C)

    # 下采样减少规模
    pixels = pixels[::row_step * col_step]
    if pixels.shape[0] > sample_max:
        pixels = pixels[:sample_max]

    # 注意：这里的 y 需要外部标注/农学参数，不在 tif 中
    y = np.zeros((pixels.shape[0],), dtype=np.float32)

    logger.info("从影像构建数据集: 特征维度 %s, 标签占位 %s", pixels.shape, y.shape)
    return pixels, y

# ------------------- End -------------------

def compute_rb_index(red: np.ndarray, green: np.ndarray, blue: np.ndarray | None = None, eps: float = 1e-6) -> np.ndarray:
    """基于 RGB 计算一个通用的绿色指数(类似 ExG/RB)，用于 AGB/PNC.

    若提供 blue，使用 ExG 形式: 2*G - R - B（先归一化到 [0,1] 避免 DN 值爆炸）。
    否则使用 (G - R) / (G + R + eps) 归一化差值（天然无量纲，无需额外归一化）。
    """
    red_f = np.asarray(red, dtype="float32")
    green_f = np.asarray(green, dtype="float32")
    if blue is not None:
        blue_f = np.asarray(blue, dtype="float32")
        # 归一化到 [0,1]：若最大值 > 1 则判定为 DN 值（0~255 或更大），做 max-norm
        max_val = float(np.nanmax([red_f.max(), green_f.max(), blue_f.max()]))
        if max_val > 1.0:
            scale = max_val if max_val > 0 else 1.0
            red_f = red_f / scale
            green_f = green_f / scale
            blue_f = blue_f / scale
        exg = 2.0 * green_f - red_f - blue_f
        return exg.astype("float32")
    denom = green_f + red_f + eps
    rb = (green_f - red_f) / denom
    return rb.astype("float32")


def compute_agb_from_rgb(red: np.ndarray, green: np.ndarray, blue: np.ndarray | None = None) -> np.ndarray:
    """从 RGB 波段计算 AGB 图.

    加入物理边界约束：限制 rb_index 域，避免二次函数在异常输入下反转飙升。
    """
    rb_index = compute_rb_index(red, green, blue).astype(np.float32)

    # 【核心防御】限制自变量域，防止二次函数反转（阈值可根据 17/18 年数据校准）
    rb_index_clipped = np.clip(rb_index, -1.0, 1.5).astype(np.float32, copy=False)

    agb = _ne_eval(
        "705.61 * (rb_index_clipped ** 2) - 3450.2 * rb_index_clipped + 1364.8",
        rb_index_clipped=rb_index_clipped,
    ).astype(np.float32, copy=False)

    # 生物量下限保护 + 消除非有限
    agb = np.clip(agb, 0.0, None).astype(np.float32, copy=False)
    agb = np.where(np.isfinite(agb), agb, 0.0).astype(np.float32, copy=False)
    return agb


def compute_pnc_from_rgb(red: np.ndarray, green: np.ndarray, blue: np.ndarray | None = None) -> np.ndarray:
    """从 RGB 波段估算 PNC 图.

    先计算 ExG/RB, 再用 calculate_pnc 经验公式反演氮浓度.
    """
    exg = compute_rb_index(red, green, blue)
    pnc = calculate_pnc(exg.astype("float32"))
    # PNC 物理上在 [0, 0.06] 左右, 做温和裁剪
    pnc = np.clip(pnc.astype("float32"), 0.0, 0.1)
    return pnc


def compute_nni_from_agb_pnc(agb: np.ndarray, pnc: np.ndarray) -> np.ndarray:
    """基于 AGB 与 PNC 计算 NNI.

    使用 calculate_nutrient_index(agb) 计算临界氮浓度 Nc (g/kg),
    将 PNC 视作质量分数, 近似转换为 g/kg 后与 Nc 比值得到 NNI.
    """
    agb_f = np.asarray(agb, dtype="float32")
    pnc_f = np.asarray(pnc, dtype="float32")
    nc = calculate_nutrient_index(agb_f).astype("float32")  # g/kg
    # 将 PNC 视作 g/g, 乘以 1000 转为 g/kg, 避免 Nc 接近 0 的除零
    with np.errstate(divide="ignore", invalid="ignore"):
        nc_safe = np.where(nc > 1e-6, nc, np.nan).astype(np.float32)
        nni = _ne_eval("(pnc_f * 1000.0) / nc_safe", pnc_f=pnc_f, nc_safe=nc_safe)
    nni = np.clip(nni.astype("float32"), 0.0, 2.0)
    return nni
