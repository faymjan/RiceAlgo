from fertilizer_calc import calculate_fertilizer_range


def test_calculate_fertilizer_range_urea_returns_ranges():
    rates = [0.5, 0.8, 1.2]
    res = calculate_fertilizer_range(rates, 'urea', 10, 25)
    assert isinstance(res, dict)
    assert 'min_rate' in res and 'max_rate' in res
    assert res['min_rate'] <= res['max_rate']
    assert 'rates' in res and len(res['rates']) == len(rates)
    assert 'stats' in res and res['stats']['min'] <= res['stats']['max']


def test_calculate_fertilizer_range_other_returns_ranges():
    rates = [0.5, 0.8, 1.2]
    res = calculate_fertilizer_range(rates, 'other', 10, 25)
    assert isinstance(res, dict)
    assert 'min_rate' in res and 'max_rate' in res
    assert res['min_rate'] <= res['max_rate']
    assert 'rates' in res and len(res['rates']) == len(rates)
    assert 'stats' in res and res['stats']['min'] <= res['stats']['max']
