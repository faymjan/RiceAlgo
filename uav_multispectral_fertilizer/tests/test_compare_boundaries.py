import os

import pytest
from tests.real_data import REAL_MULTISPECTRAL_TIF


def _has_real_test_tif(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 0


@pytest.mark.slow
def test_compare_boundaries_faycn_self(tmp_path):
    """A sanity test: comparing faycn.shp to itself should yield identical footprints."""
    from tools.compare_boundaries import compare_boundaries

    raster = str(REAL_MULTISPECTRAL_TIF)
    boundary = os.path.join('resources', 'input', 'faycn.shp')

    if not (_has_real_test_tif(raster) and os.path.exists(boundary)):
        pytest.skip('SKIP_REASON=manual faycn.shp reference boundary missing;解除条件=提供可追溯人工边界;不影响当前raster-footprint AOI接入')

    report = compare_boundaries(raster, boundary, boundary)

    assert report['diff']['pixel_delta'] == 0
    assert report['diff']['area_delta_m2'] == pytest.approx(0.0, abs=1e-6)
    assert report['diff']['bounds_iou'] == pytest.approx(1.0, abs=1e-9)


@pytest.mark.slow
def test_compare_boundaries_faycn_smoke(tmp_path):
    """Smoke test: boundary comparison runs end-to-end with faycn.shp.

    Tests should only depend on the canonical faycn boundary fixture.
    """
    from tools.compare_boundaries import compare_boundaries

    raster = str(REAL_MULTISPECTRAL_TIF)
    faycn = os.path.join('resources', 'input', 'faycn.shp')
    b = faycn

    if not (_has_real_test_tif(raster) and os.path.exists(faycn)):
        pytest.skip('SKIP_REASON=manual faycn.shp reference boundary missing;解除条件=提供可追溯人工边界;不影响当前raster-footprint AOI接入')


    report = compare_boundaries(raster, faycn, b)
    assert report['a']['pixel_count'] > 0
    assert report['b']['pixel_count'] > 0
    assert 0.0 <= report['diff']['bounds_iou'] <= 1.0

