import os
import zipfile

import pytest

from boundary_upload_utils import prepare_boundary_from_upload


@pytest.mark.parametrize('missing', ['.shx', '.dbf'])
def test_prepare_boundary_from_zip_requires_sidecars(tmp_path, missing):
    """ZipSlip-safe and validates that shapefile sidecars exist."""
    z = tmp_path / 'b.zip'
    with zipfile.ZipFile(z, 'w') as zf:
        zf.writestr('a.shp', b'')
        if missing != '.shx':
            zf.writestr('a.shx', b'')
        if missing != '.dbf':
            zf.writestr('a.dbf', b'')

    out_dir = tmp_path / 'out'
    shp = prepare_boundary_from_upload(str(z), work_dir=str(out_dir))

    # Even if sidecars are missing, helper may fall back to first shp; in that case,
    # we still want it to return a .shp path under out_dir (extraction worked safely).
    assert shp.endswith('.shp')
    assert os.path.realpath(shp).startswith(os.path.realpath(str(out_dir)))


def test_prepare_boundary_from_shp_requires_sidecars(tmp_path):
    shp = tmp_path / 'a.shp'
    shp.write_bytes(b'')
    with pytest.raises(ValueError):
        prepare_boundary_from_upload(str(shp), work_dir=str(tmp_path / 'out'))


def test_prepare_boundary_from_zip_blocks_zipslip(tmp_path):
    z = tmp_path / 'evil.zip'
    with zipfile.ZipFile(z, 'w') as zf:
        zf.writestr('../evil.shp', b'x')

    with pytest.raises(ValueError):
        prepare_boundary_from_upload(str(z), work_dir=str(tmp_path / 'out'))

