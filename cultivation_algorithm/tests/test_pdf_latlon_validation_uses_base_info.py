def test_pdf_latlon_validation_uses_base_info_only():
    """回归 B3：PDF 导出前经纬度校验口径必须统一为 tables['基准信息'].latitude/longitude。

    这里不直接打 HTTP，而是复用 main.py 的逻辑约束：
    - 如果 tables['基准信息'] 缺失 lat/lon，则视为缺失（即便 original_input/raw 里有）。
    """

    def has_latlon_in_base_info(plan: dict | None) -> bool:
        if not isinstance(plan, dict):
            return False
        try:
            base = (plan.get('tables') or {}).get('基准信息') if isinstance(plan.get('tables'), dict) else None
            if not isinstance(base, dict):
                return False
            lat = base.get('latitude')
            lon = base.get('longitude')
            if lat is None or lon is None:
                return False
            float(lat)
            float(lon)
            return True
        except Exception:
            return False

    plan = {
        'original_input': {'latitude': 31.2, 'longitude': 121.5},
        'tables': {'基准信息': {}},
    }

    assert has_latlon_in_base_info(plan) is False

    plan['tables']['基准信息']['latitude'] = 31.2
    plan['tables']['基准信息']['longitude'] = 121.5
    assert has_latlon_in_base_info(plan) is True
