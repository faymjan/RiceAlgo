'''
    配置管理
'''

import os
from pathlib import Path

# 项目根目录
BASE_DIR = Path(__file__).resolve().parent
RESOURCES_DIR = BASE_DIR / "resources"

# 统一规定：默认输入、输出、临时目录
DEFAULT_INPUT_BASE = RESOURCES_DIR / "input"
DEFAULT_OUTPUT_BASE = RESOURCES_DIR / "outputs"
DEFAULT_TMP_ROOT = RESOURCES_DIR / "tmp"

# 允许用环境变量覆盖（上线时可改成 /data/output 这种绝对路径）
INPUT_BASE = Path(os.environ.get("INPUT_BASE", str(DEFAULT_INPUT_BASE))).expanduser().resolve()
OUTPUT_BASE = Path(os.environ.get("OUTPUT_BASE", str(DEFAULT_OUTPUT_BASE))).expanduser().resolve()
TMP_ROOT = Path(os.environ.get("TMP_ROOT", str(DEFAULT_TMP_ROOT))).expanduser().resolve()

# 对外静态访问前缀
OUTPUT_URL_PREFIX = os.environ.get("OUTPUT_URL_PREFIX", "/_out/").rstrip("/") + "/"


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
        self.output_root = OUTPUT_BASE if output_root is None else Path(output_root).resolve()
        # 具体任务输出目录由 make_output_dir 统一生成；这里仅占位
        self.output_dir = None

        # 施肥模型参数
        self.Ns = Ns                  # 标准施氮量 kg/ha
        self.DAT = DAT                # 移栽后天数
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
