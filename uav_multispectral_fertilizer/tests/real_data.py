from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_MULTISPECTRAL_TIF = (
    PROJECT_ROOT
    / "resources"
    / "input"
    / "task_89873f516ade47ff8af162eccf45a11d"
    / "one.tif"
)
REAL_MULTISPECTRAL_AOI = (
    PROJECT_ROOT
    / "resources"
    / "input"
    / "golden_cases"
    / "one_raster_footprint.geojson"
)


def has_real_multispectral_tif() -> bool:
    return REAL_MULTISPECTRAL_TIF.is_file() and REAL_MULTISPECTRAL_TIF.stat().st_size > 0
