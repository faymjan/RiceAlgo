import numpy as np
import pytest

from prescription_service import generate_prescription


def test_level_rates_len_mismatch_raises_value_error(monkeypatch, tmp_path):
    # 避免真正跑模型/读影像：启用 FAST_MODE
    monkeypatch.setenv('FAST_MODE', '1')

    # levels=3, 但只给 2 个 rate
    with pytest.raises(ValueError, match='level_rates.*levels'):
        generate_prescription(
            multi_band_path='dummy.tif',
            output_root=str(tmp_path),
            levels=3,
            level_rates=[100, 200],
        )


def test_near_constant_classification_degenerates_to_single_level(caplog):
    from prescription_service import _classify_prescription

    fert = np.full((10, 10), 123.00001, dtype=np.float32)
    fert[0, 0] = 123.00002  # range=1e-5 < 1e-4

    with caplog.at_level('WARNING'):
        level_map, thresholds = _classify_prescription(fert, levels=3, mode='kmeans')

    assert set(np.unique(level_map).tolist()) == {0}
    assert thresholds
    assert any('自动退化为单级' in rec.message for rec in caplog.records)

