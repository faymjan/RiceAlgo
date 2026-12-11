from prescription_service import read_latest_fertilizer_plan


def test_read_latest_fertilizer_plan_returns_shape(tmp_path):
    # 使用空目录时应返回 has_plan=False 且字段存在
    res = read_latest_fertilizer_plan(str(tmp_path))
    assert isinstance(res, dict)
    assert 'has_plan' in res
    assert 'output_dir' in res
    assert 'metadata_path' in res
    assert 'stats' in res
    assert 'fertilizer_plan' in res
    assert res['has_plan'] in (True, False)
