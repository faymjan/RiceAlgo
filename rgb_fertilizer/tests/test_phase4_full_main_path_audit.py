from __future__ import annotations

import inspect

import prescription_service as service


def test_rgb_full_main_path_no_full_array_production_dispatch():
    assert hasattr(service.generate_prescription, "__wrapped__")
    wrapper_source = inspect.getsource(service._rgb_bounded_entrypoint)
    production_source = inspect.getsource(service.generate_prescription.__wrapped__)
    bounded_source = inspect.getsource(service._rgb_compute_chain_disk_backed)

    assert "TemporaryRasterWorkspace" in wrapper_source
    assert "estimate_temp_storage_bytes" in wrapper_source
    assert "_rgb_bbox_bands_disk_backed" in production_source
    assert "crop_raster_to_disk_backed_arrays" in production_source
    assert "_rgb_compute_chain_disk_backed" in production_source
    assert "_classify_prescription(" in production_source
    assert "_classify_prescription_disk_backed" in inspect.getsource(service._classify_prescription)
    assert "_rgb_build_prescription_disk_backed" in production_source
    assert "_rgb_memmap" in bounded_source
    assert "for rows, cols in _rgb_tiles" in bounded_source


def test_rgb_report_consumers_use_bounded_stats_and_preview():
    production_source = inspect.getsource(service.generate_prescription.__wrapped__)
    assert "_rgb_array_stats" in production_source
    assert "_rgb_preview_sample" in production_source
    assert "_rgb_value_counts" in production_source
    assert "_rgb_raster_max_abs_difference" in production_source
