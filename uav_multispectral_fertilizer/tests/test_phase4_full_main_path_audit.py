from __future__ import annotations

import inspect

import prescription_service as service


def test_m3m_full_main_path_no_full_array_production_dispatch():
    assert hasattr(service.generate_prescription, "__wrapped__")
    wrapper_source = inspect.getsource(service._m3m_bounded_entrypoint)
    production_source = inspect.getsource(service.generate_prescription.__wrapped__)
    bounded_source = inspect.getsource(service._m3m_compute_continuous_disk_backed)

    assert "TemporaryRasterWorkspace" in wrapper_source
    assert "_m3m_temp_plan_for_input" in wrapper_source
    assert "crop_raster_to_disk_backed_arrays" in production_source
    assert "_m3m_compute_continuous_disk_backed" in production_source
    assert "_classify_prescription(" in production_source
    assert "_classify_prescription_disk_backed" in inspect.getsource(service._classify_prescription)
    assert "_m3m_memmap" in bounded_source
    assert "_m3m_fast_gaussian_disk" in bounded_source
    assert "for rows, cols in _m3m_tiles" in bounded_source


def test_m3m_temp_estimate_models_full_source_then_reduced_working_grid():
    # This is the metadata geometry of the 963 MB representative M3M input
    # after its read-only EPSG:4326 VRT preflight.  Five crop bands remain at
    # full resolution, while post-0.5 m work surfaces are 13x reduced.
    required = service.estimate_m3m_temp_storage_bytes(
        4807,
        11747,
        source_band_count=5,
        preprocess_step=13,
    )
    legacy_overestimate = 4807 * 11747 * 45 * 4 * 1.20

    assert required < legacy_overestimate / 4
    assert required > 1 * 1024**3
    assert required < 2 * 1024**3


def test_m3m_temp_estimate_is_conservative_when_preprocessing_is_unavailable():
    no_preprocess = service.estimate_m3m_temp_storage_bytes(
        1000,
        800,
        source_band_count=5,
        preprocess_step=1,
    )
    with_preprocess = service.estimate_m3m_temp_storage_bytes(
        1000,
        800,
        source_band_count=5,
        preprocess_step=10,
    )

    assert no_preprocess > with_preprocess


def test_m3m_report_consumers_use_bounded_stats_histogram_and_preview():
    production_source = inspect.getsource(service.generate_prescription.__wrapped__)
    assert "_m3m_stats" in production_source
    assert "_m3m_histogram" in production_source
    assert "_m3m_value_samples" in production_source
    assert "_m3m_read_band_disk_backed" in production_source
