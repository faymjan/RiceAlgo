import inspect

import agronomy_config
import file_utils
import sam_runtime
import web_app


def test_agronomy_config_public_contract_signatures_stable():
    normalize_sig = inspect.signature(agronomy_config.normalize_crop_type)
    snapshot_sig = inspect.signature(agronomy_config.get_agronomy_config_snapshot)

    assert list(normalize_sig.parameters.keys()) == ['crop_type']
    assert list(snapshot_sig.parameters.keys()) == ['dat', 'crop_type', 'region_code']


def test_agronomy_config_normalize_crop_type_behavior():
    assert agronomy_config.normalize_crop_type('rice') == 'rice'
    assert agronomy_config.normalize_crop_type('WHEAT') == 'wheat'
    # Unknown crop must fall back to rice for backward compatibility.
    assert agronomy_config.normalize_crop_type('unknown_crop') == 'rice'


def test_sam_runtime_public_contract_signatures_stable():
    build_sig = inspect.signature(sam_runtime.build_sam_generator)
    get_sig = inspect.signature(sam_runtime.get_sam_generator)
    device_sig = inspect.signature(sam_runtime.get_sam_runtime_device)

    assert list(build_sig.parameters.keys()) == []
    assert list(get_sig.parameters.keys()) == []
    assert list(device_sig.parameters.keys()) == []


def test_file_utils_merge_single_bands_contract_signature_stable():
    sig = inspect.signature(file_utils.merge_single_bands_to_multiband)
    assert list(sig.parameters.keys()) == ['band_paths_dict', 'output_path', 'band_order']


def test_file_utils_export_groups_contract_functions_present():
    # Canonical grouped naming exposed for display/export responsibility boundaries.
    assert callable(file_utils.preview_export_geotiff)
    assert callable(file_utils.machine_export_geotiff)
    assert callable(file_utils.reproject_raster_to_wgs84)

    # Backward-compatible names are still kept as migration shims.
    assert callable(file_utils.save_preview_geotiff)
    assert callable(file_utils.save_machine_prescription_geotiff)
    assert callable(file_utils.reproject_to_wgs84)


def test_openapi_primary_paths_present_after_route_split():
    schema = web_app.app.openapi()
    paths = schema.get('paths') or {}

    expected = {
        '/api/upload-preview-sr': 'post',
        '/api/extract-boundary-sr-aoi': 'post',
        '/api/extract-boundary-sr': 'post',
        '/api/gen-rx-from-upload': 'post',
        '/api/gen-rx-from-auto': 'post',
        '/api/rx-download/{filename}': 'get',
        '/api/download-pack/{group}/{task_basename}': 'get',
        '/api/download-zip/{task_basename}': 'get',
    }

    for path, method in expected.items():
        assert path in paths
        assert method in (paths.get(path) or {})


def test_openapi_primary_paths_not_deprecated():
    schema = web_app.app.openapi()
    paths = schema.get('paths') or {}

    primary_ops = [
        ('/api/extract-boundary-sr-aoi', 'post'),
        ('/api/extract-boundary-sr', 'post'),
        ('/api/gen-rx-from-upload', 'post'),
        ('/api/gen-rx-from-auto', 'post'),
    ]

    for path, method in primary_ops:
        op = ((paths.get(path) or {}).get(method) or {})
        # 主链路接口必须保持非 deprecated，避免被误标为兼容接口。
        assert op.get('deprecated') is not True


