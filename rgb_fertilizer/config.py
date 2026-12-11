'''
    配置管理
'''

import os
from datetime import datetime


class Config:
    def __init__(self, input_dir="resources/input/", output_root="resources/output/", Ns=100, DAT=30, shapefile_step=10, raster_width=1000,
                 multi_band_filename="multi_band_image.tif", multi_band_path=None,
                 fertilizer_type="urea", nitrogen_percent=None, levels=3, level_rates=None, classification_mode="kmeans",
                 x_mode: str = "rb", pnc_scale: float = 1000.0,
                 boundary_mode: str = "auto", field_boundary_path: str | None = None,
                 crop_variety: str = "general"):
        # 输入主体：田块边界(可选) + RGB影像
        self.boundary_mode = str(boundary_mode or "auto").lower()

        # 边界文件：仅当调用方显式传入时才使用；默认不强绑任何 shp。
        # 这样支持“只上传影像即可计算处方”的工作流。
        self.field_boundary_path = field_boundary_path if field_boundary_path else None

        self.multi_band_path = multi_band_path if multi_band_path else os.path.join(input_dir, multi_band_filename)

        # 输出根目录与时间戳子目录
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        self.output_root = output_root
        self.output_dir = os.path.join(self.output_root, f"nyygfx_{timestamp}_rgb")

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

        # RGB 论文口径参数
        self.x_mode = x_mode
        self.pnc_scale = float(pnc_scale) if pnc_scale is not None else 1000.0
        self.crop_variety = str(crop_variety or "general").strip().lower()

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
