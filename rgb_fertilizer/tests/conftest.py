import os
import sys
from pathlib import Path
from dataclasses import dataclass

import pytest

pytest_plugins = ["tests.plugin_run_slow"]

import geopandas as gpd
from shapely.geometry import box
import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.windows import from_bounds as window_from_bounds

ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

os.environ.setdefault("OMP_NUM_THREADS", "1")

# --- Hang diagnostics (pytest exit / teardown) ---
# If the test process gets stuck (common on Windows with background threads/process pools),
# dump all thread stacks after N seconds.
try:
    import faulthandler

    _HANG_DUMP_SECONDS = int(os.environ.get("PYTEST_HANG_DUMP_SECONDS", "60"))
    if _HANG_DUMP_SECONDS > 0:
        faulthandler.enable()
        faulthandler.dump_traceback_later(_HANG_DUMP_SECONDS, repeat=True)
except Exception:
    pass

RESOURCES_DIR = Path(ROOT_DIR) / "resources" / "input"
RGB_FULL = RESOURCES_DIR / "0724RGB_transparent_mosaic_group1_wgs84.tif"
RGB_FALLBACK = RESOURCES_DIR / "0724RGB_transparent_mosaic_group1.tif"
# New fallback for this repo snapshot: use the 20230802 sample if 0724* isn't present.
RGB_FALLBACK2 = RESOURCES_DIR / "20230802 RGB_transparent_mosaic_group1.tif"
RGB_CLIP = RESOURCES_DIR / "0724RGB_clip_field.tif"
FIELD_SHAPE = RESOURCES_DIR / "faycn.shp"
RGB_EXTERNAL_TEST_ASSET = Path(os.environ["RGB_TEST_ASSET"]).resolve() if os.environ.get("RGB_TEST_ASSET") else None
WINDOW_SIZE = 512


@dataclass
class ClipWindow:
    col_off: int
    row_off: int
    width: int
    height: int


def _mask_clip_with_shape(src, shape_path):
    gdf = gpd.read_file(shape_path)
    if gdf.empty:
        raise RuntimeError("faycn.shp 无任何要素，无法裁剪。")
    if gdf.crs != src.crs:
        gdf = gdf.to_crs(src.crs)
    raster_box = box(*src.bounds)
    gdf = gdf[gdf.intersects(raster_box)]
    if gdf.empty:
        raise RuntimeError("faycn.shp 与影像无相交要素，请检查数据。")
    bounds = gdf.total_bounds
    left = max(bounds[0], src.bounds.left)
    bottom = max(bounds[1], src.bounds.bottom)
    right = min(bounds[2], src.bounds.right)
    top = min(bounds[3], src.bounds.top)
    if left >= right or bottom >= top:
        raise RuntimeError("faycn.shp 与影像交集为空，请检查数据。")
    window = window_from_bounds(left, bottom, right, top, src.transform)
    window = window.round_offsets().round_lengths()
    data = src.read(window=window)
    transform = rasterio.windows.transform(window, src.transform)
    geom_list = [geom for geom in gdf.geometry if geom and not geom.is_empty]
    mask_arr = geometry_mask(
        geom_list,
        out_shape=(data.shape[1], data.shape[2]),
        transform=transform,
        invert=True,
    )
    if mask_arr.ndim == 2:
        mask_arr = np.broadcast_to(mask_arr, (data.shape[0], mask_arr.shape[0], mask_arr.shape[1]))
    data = np.where(mask_arr, data, 0)
    profile = src.profile
    profile.update({
        "height": data.shape[1],
        "width": data.shape[2],
        "transform": transform,
    })
    return data, profile


def _ensure_rgb_clip() -> Path:
    import rasterio

    if RGB_CLIP.exists():
        return RGB_CLIP
    if RGB_FULL.exists():
        source_path = RGB_FULL
    elif RGB_FALLBACK.exists():
        source_path = RGB_FALLBACK
    elif RGB_EXTERNAL_TEST_ASSET and RGB_EXTERNAL_TEST_ASSET.exists():
        source_path = RGB_EXTERNAL_TEST_ASSET
    else:
        source_path = RGB_FALLBACK2
    if not source_path.exists():
        raise FileNotFoundError(
            f"测试影像缺失: {RGB_FULL} 或 {RGB_FALLBACK} 或 {RGB_FALLBACK2}; "
            "也可通过 RGB_TEST_ASSET 指向仓库外只读 RGB 影像"
        )
    with rasterio.open(source_path) as src:
        if FIELD_SHAPE.exists() and source_path != RGB_EXTERNAL_TEST_ASSET:
            try:
                data, profile = _mask_clip_with_shape(src, FIELD_SHAPE)
            except Exception as exc:
                raise RuntimeError(f"faycn.shp 裁剪失败: {exc}")
        else:
            window = rasterio.windows.Window(
                col_off=max(0, (src.width - min(WINDOW_SIZE, src.width)) // 2),
                row_off=max(0, (src.height - min(WINDOW_SIZE, src.height)) // 2),
                width=min(WINDOW_SIZE, src.width),
                height=min(WINDOW_SIZE, src.height),
            )
            data = src.read(window=window)
            profile = src.profile
            profile.update({
                "height": data.shape[1],
                "width": data.shape[2],
                "transform": rasterio.windows.transform(window, src.transform),
            })
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    with rasterio.open(RGB_CLIP, "w", **profile) as dst:
        dst.write(data)
    return RGB_CLIP


@pytest.fixture(scope="session")
def rgb_test_tif():
    return str(RGB_CLIP if RGB_CLIP.exists() else _ensure_rgb_clip())


@pytest.fixture()
def tmp_output_root(tmp_path):
    out = tmp_path / "outputs"
    out.mkdir(parents=True, exist_ok=True)
    return str(out)


def pytest_sessionfinish(session, exitstatus):
    """Last-chance cleanup to avoid pytest hanging on exit due to background executors.

    Some tests instantiate TestClient without a context manager, so FastAPI shutdown events
    may not fire deterministically. We force-close the web_app background executor if present.
    """
    try:
        import faulthandler

        faulthandler.cancel_dump_traceback_later()
    except Exception:
        pass

    try:
        import web_app  # noqa: F401
        shutdown = getattr(web_app, '_shutdown_background_executor_impl', None)
        if callable(shutdown):
            shutdown()
    except Exception:
        pass


import web_app


@pytest.fixture(autouse=True)
def _isolate_web_app_progress_manager(monkeypatch):
    """Ensure tests don't leak web_app.app.state.progress_manager across the suite."""
    original = getattr(web_app.app.state, 'progress_manager', None)
    # Always start each test from the module-level default.
    web_app.app.state.progress_manager = web_app.progress_manager
    try:
        yield
    finally:
        if original is None:
            # Keep a sane default rather than leaving a foreign instance behind.
            web_app.app.state.progress_manager = web_app.progress_manager
        else:
            web_app.app.state.progress_manager = original


@pytest.fixture(autouse=True)
def speed_up_raster_compute_for_tests(monkeypatch, request):
    """Force tiny compute size in tests while keeping real raster I/O.

    This keeps all rasterio open/read/write paths real, but ensures the pipeline
    downsamples aggressive enough that numpy/KMeans/plotting are fast.

    Notes
    -----
    - For tests marked as `raster_io`, we *don't* override SMART_MAX_PIXELS_FOR_COMPUTE,
      so those integration tests can exercise a more realistic pipeline.
    - You can always override for any run by explicitly setting SMART_MAX_PIXELS_FOR_COMPUTE.
    """
    if request.node.get_closest_marker('raster_io') is not None:
        yield
        return

    if os.environ.get('SMART_MAX_PIXELS_FOR_COMPUTE') is None:
        monkeypatch.setenv('SMART_MAX_PIXELS_FOR_COMPUTE', '100')
    yield

