'''
    配置管理
'''

import os
from pathlib import Path
from agronomy_config import (
    AGRONOMY_CONFIG_VERSION,
    AGRONOMY_THRESHOLDS,
    CROP_STAGE_CONFIG_MAP,
    RICE_STAGE_CONFIG,
    WHEAT_STAGE_CONFIG,
    get_crop_stage_params,
    get_agronomy_config_snapshot,
    get_rice_stage_params,
    get_wheat_stage_params,
)

# 项目根目录
BASE_DIR = Path(__file__).resolve().parent
RESOURCES_DIR = BASE_DIR / "resources"

# 统一规定：默认输入、输出、临时目录
DEFAULT_INPUT_BASE = RESOURCES_DIR / "input"
DEFAULT_OUTPUT_BASE = RESOURCES_DIR / "outputs"
DEFAULT_TMP_ROOT = RESOURCES_DIR / "tmp"

# 允许用环境变量覆盖（上线时可改成 /data/outputs 这种绝对路径）
def get_input_base() -> Path:
    return Path(os.getenv("INPUT_BASE", str(DEFAULT_INPUT_BASE))).expanduser().resolve()


def get_output_base() -> Path:
    return Path(os.getenv("OUTPUT_BASE", str(DEFAULT_OUTPUT_BASE))).expanduser().resolve()


def get_tmp_root() -> Path:
    return Path(os.getenv("TMP_ROOT", str(DEFAULT_TMP_ROOT))).expanduser().resolve()


INPUT_BASE = get_input_base()
OUTPUT_BASE = get_output_base()
TMP_ROOT = get_tmp_root()

# 对外静态访问前缀
def get_output_url_prefix() -> str:
    return os.getenv("OUTPUT_URL_PREFIX", "/_out/").rstrip("/") + "/"


OUTPUT_URL_PREFIX = get_output_url_prefix()

APP_LOGGER_NAMESPACE = os.getenv('APP_LOGGER_NAMESPACE', 'smart_crop_app').strip() or 'smart_crop_app'
TASK_LOGGER_NAMESPACE = os.getenv('TASK_LOGGER_NAMESPACE', 'smart_crop_tasks').strip() or 'smart_crop_tasks'
TASK_QUEUE_NAME = (
    os.getenv('SMART_CROP_QUEUE')
    or os.getenv('SMART_RICE_QUEUE')
    or 'smart_crop'
).strip() or 'smart_crop'
WEB_API_TITLE = os.getenv('WEB_API_TITLE', 'Crop Fertilizer Service - SAT').strip() or 'Crop Fertilizer Service - SAT'


# ---------------------------------------------------------------------------
# 亩/公顷换算常量 — 禁止在其他文件内硬编码 666.67 / /15.0 / *15.0
# 1 公顷 = 15 亩；1 亩 = 10000/15 m²
# ---------------------------------------------------------------------------
MU_PER_HA: float = 15.0
M2_PER_MU: float = 10000.0 / 15.0          # ≈ 666.6̄ m²/亩
KG_HA_TO_KG_MU: float = 1.0 / MU_PER_HA   # kg/ha → kg/亩
KG_MU_TO_KG_HA: float = MU_PER_HA          # kg/亩 → kg/ha


class PrescriptionError(ValueError):
    """Tagged business error compatible with legacy '[CODE] message' parsing."""

    def __init__(self, code: str, user_msg: str, detail: str = ""):
        self.code = str(code or "PARAM_INVALID").strip().upper() or "PARAM_INVALID"
        self.user_msg = str(user_msg or "参数错误，请检查输入后重试。").strip()
        self.detail = str(detail or "").strip()
        super().__init__(self.to_tagged_message())

    def to_tagged_message(self) -> str:
        suffix = f" | detail={self.detail}" if self.detail else ""
        return f"[{self.code}] {self.user_msg}{suffix}"



class Config:
    def __init__(self, input_dir="resources/input/", output_root: str | None = None, Ns=100, DAT=30, shapefile_step=10, raster_width=1000,
                 multi_band_filename="multi_band_image.tif", multi_band_path=None, band_order="R,G,B,RE,NIR",
                 fertilizer_type="urea", nitrogen_percent=None, levels=3, level_rates=None, classification_mode="kmeans"):
        # 输入主体：田块边界 + 多波段影像
        self.field_boundary_path = os.path.join(input_dir, "faycn.shp")
        self.multi_band_path = multi_band_path if multi_band_path else os.path.join(input_dir, multi_band_filename)
        self.band_order_raw = band_order  # 保留原始输入（可能是 AUTO）
        self.band_order = [b.strip().upper() for b in band_order.split(',')] if band_order.upper() != 'AUTO' else None
        # 历史单波段路径仅用于兼容老脚本，不参与主流程
        self.red_path = None
        self.green_path = None
        self.blue_path = None
        self.rededge_path = None
        self.nir_path = None

        # 输出根目录：只保留 output_root，不在 Config 内部创建/拼接具体任务目录
        self.output_root = get_output_base() if output_root is None else Path(output_root).resolve()
        # 具体任务输出目录由 make_output_dir 统一生成；这里仅占位
        self.output_dir = None

        # 施肥模型参数
        self.Ns = Ns                  # 标准施氮量 kg/ha
        self.DAT = DAT                # 生育天数（历史字段名 DAT 保持兼容）
        self.shapefile_step = shapefile_step
        self.raster_width = raster_width

        # --- 新增：肥料参数 ---
        self.fertilizer_type = fertilizer_type
        self.classification_mode = classification_mode
        self.levels = levels
        self.level_rates = level_rates  # list or None (kg肥料/ha)

        # 肥料含氮率推断（百分比 -> 小数）
        default_percent_map = {
            'urea': 46.0,
            'ammonium_sulfate': 21.0,
            'mono_ammonium_phosphate': 11.0
        }
        if fertilizer_type == 'custom':
            if nitrogen_percent is None:
                raise ValueError("自定义肥料需提供 --nitrogen-percent")
            self.nitrogen_percent = float(nitrogen_percent)
        else:
            self.nitrogen_percent = default_percent_map.get(fertilizer_type, 46.0)
        self.nitrogen_fraction = self.nitrogen_percent / 100.0  # 氮占比（0-1）

        # 若用户未提供每级施肥量，则晚些在主流程中按最大最小施肥量自动生成
        if self.level_rates is not None:
            # 转换为 numpy 友好格式
            try:
                self.level_rates = [float(x) for x in self.level_rates]
            except Exception:
                raise ValueError("level_rates 必须为数值列表")
