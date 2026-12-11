from fertilizer_splitting import build_default_stage_splits, split_amount_exact
from generate_full_plan import compute_fertilizer_plan


def test_split_amount_exact_preserves_sum_with_zero_weight_stages():
    split = split_amount_exact(120.1, {"基施": 0.5, "分蘖肥": 0.0, "穗肥": 0.5}, decimals=1)

    assert split == {"基施": 60.0, "分蘖肥": 0.0, "穗肥": 60.1}
    assert round(sum(split.values()), 1) == 120.1


def test_build_default_stage_splits_uses_agronomic_defaults():
    split = build_default_stage_splits({"N": 100.1, "P2O5": 90.1, "K2O": 120.1}, decimals=1)

    assert split["N"] == {"基施": 40.1, "分蘖肥": 35.0, "穗肥": 25.0}
    assert round(sum(split["N"].values()), 1) == 100.1
    assert split["P2O5"] == {"基施": 90.1, "分蘖肥": 0.0, "穗肥": 0.0}
    assert split["K2O"] == {"基施": 60.0, "分蘖肥": 0.0, "穗肥": 60.1}


def test_compute_fertilizer_plan_uses_exact_shared_splits_for_p_and_k():
    plan = compute_fertilizer_plan(
        100.1,
        base_N_for_ratio=100.1,
        npk_ratio={"N": 1.0, "P2O5": 0.9, "K2O": 1.2},
        phase_ratio={"基施": 0.4, "分蘖肥": 0.35, "穗肥": 0.25},
        decimals=1,
    )

    assert plan["总量"] == {"N": 100.1, "P2O5": 90.1, "K2O": 120.1}
    assert plan["阶段拆分"]["P2O5"] == {"基施": 90.1, "分蘖肥": 0.0, "穗肥": 0.0}
    assert plan["阶段拆分"]["K2O"] == {"基施": 60.0, "分蘖肥": 0.0, "穗肥": 60.1}
    assert round(sum(plan["阶段拆分"]["N"].values()), 1) == plan["总量"]["N"]
    assert round(sum(plan["阶段拆分"]["P2O5"].values()), 1) == plan["总量"]["P2O5"]
    assert round(sum(plan["阶段拆分"]["K2O"].values()), 1) == plan["总量"]["K2O"]
