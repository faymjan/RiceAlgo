import os
from models import InputModel
from calculations import prepare_db_record_with_results
from persistence import save_record_to_sqlite, read_all_records


def test_sqlite_persistence_roundtrip(tmp_path):
    # 使用临时 db 路径，避免污染仓库
    db_file = tmp_path / "test_records.db"

    payload = {
        "cultivar": {"gw": 25.0, "panicle_grain_number": 120, "LASSh": 150.0, "LAI_max": 3.0, "k_ext": 0.5, "Io": 200.0},
        "targetYield": 400,
        "STR": 100.0,
        "TNR": 200.0,
    }

    im = InputModel.model_validate(payload)
    rec = prepare_db_record_with_results(im)

    # 保存到 sqlite 并读取回
    rowid = save_record_to_sqlite(rec, str(db_file))
    assert isinstance(rowid, int) and rowid > 0

    rows = read_all_records(str(db_file))
    assert len(rows) >= 1

    last = rows[-1]["payload"]
    # 验证 computed 存在且包含关键字段
    assert 'computed' in last
    assert 'SR_seeds_per_ha' in last['computed']
    assert 'OPD_plants_per_m2' in last['computed']
    # TNRin 可能为数值或 None，但字段应存在
    assert 'TNRin_kg_ha' in last['computed']

