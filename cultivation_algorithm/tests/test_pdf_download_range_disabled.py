import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    # Ensure auth doesn't interfere with this test
    monkeypatch.delenv("ENABLE_AUTH", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    from main import app

    return TestClient(app)


def test_full_plan_pdf_sets_accept_ranges_none(client, monkeypatch):
    # Avoid heavy PDF generation: patch render_pdf to write a tiny file
    import report_pdf

    def fake_render_pdf(context, pdf_path):
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF-1.4\n%fake\n")

    monkeypatch.setattr(report_pdf, "render_pdf", fake_render_pdf)

    # Also patch build_full_plan to a minimal plan structure that satisfies strict normalization
    import main

    monkeypatch.setattr(
        main,
        "build_full_plan",
        lambda data: {
            "summary": {"目标产量_kg每亩": 600, "recommended_N_final_kg_ha": 150},
            "tables": {"水分管理": {"growth_stage_water": {"total_irrigation_mm": 5}}},
            "weather": {"daily": [{"rain_mm": 1.0}, {"rain_mm": 2.0}]},
            "recommendations": {},
        },
    )

    r = client.post("/v1/full-plan/pdf", json={"targetYield": 600})
    assert r.status_code == 200
    assert r.headers.get("accept-ranges") == "none"
    assert r.headers.get("content-type", "").startswith("application/pdf")


def test_full_plan_pdf2_accepts_client_plan_and_sets_accept_ranges_none(client, monkeypatch):
    import report_pdf

    def fake_render_pdf(context, pdf_path):
        with open(pdf_path, "wb") as f:
            f.write(b"%PDF-1.4\n%fake\n")

    monkeypatch.setattr(report_pdf, "render_pdf", fake_render_pdf)

    # If endpoint incorrectly recomputes, this will raise and fail the test.
    import main

    def boom(_data):
        raise AssertionError("build_full_plan should not be called when plan is provided")

    monkeypatch.setattr(main, "build_full_plan", boom)

    # Provide required strict-normalization inputs.
    plan = {
        "summary": {
            "预测产量_kg每亩": 600,
            "recommended_N_final_kg_ha": 150,
        },
        "tables": {
            "水分管理": {"growth_stage_water": {"total_irrigation_mm": 5}},
        },
        "weather": {"daily": [{"rain_mm": 1.0}, {"rain_mm": 2.0}]},
        "recommendations": {},
    }

    r = client.post(
        "/v1/full-plan/pdf2",
        json={"plan": plan, "payload": {"targetYield": 600}},
    )
    assert r.status_code == 200
    assert r.headers.get("accept-ranges") == "none"
    assert r.headers.get("content-type", "").startswith("application/pdf")


def test_pdf_accepts_client_plan_json(client):
    # Minimal plan that report_pdf.build_pdf_context can handle (needs summary/tables).
    # We don't assert PDF content here, only that the endpoint returns a PDF file.
    plan = {
        'summary': {
            '栽培品种': '南粳46',
            '目标产量_kg每亩': 900,
            '预测产量_kg每亩': 800,
            '播种期': '2026-01-09',
            '移栽期': '2026-01-20',
            'recommended_N_final_kg_ha': 150,
        },
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '气象数据': {},
            '肥料施用': {},
            '生育进程': {},
            '群体特征': {},
            '植物保护': {},
            '扩展计算': {},
            '水分管理': {'growth_stage_water': {'total_irrigation_mm': 5}},
            '产量与构成': {
                '有效穗数_穗每平方米': 280,
                '每穗粒数_粒每穗': 120,
                '结实率': 0.9,
                '千粒重_g每1000粒': 25,
                '亩穗数_万每亩': 280 * 0.06666667,
                '组成法预测产量_kg每亩': 280 * 120 * 0.9 * 25 * 0.0006666667,
                '预测产量_kg每亩': 800,
                '应激调整后预测产量_kg每亩': 760,
                '基本苗数_株每平方米': 25,
                '结实率_%': 90,
            },
        },
        'weather': {'daily': [{'rain_mm': 1.0}, {'rain_mm': 2.0}]},
        'recommendations': {},
        'diagnostics': {},
        'original_input': {'targetYield': 900, 'plantingVariety': '南粳46', 'location': '31.2,121.4'},
    }

    r = client.post('/v1/full-plan/pdf', json={'plan_json': plan, 'payload': {'location': '31.2,121.4', 'targetYield': 900}})
    assert r.status_code == 200, r.text
    assert r.headers.get('content-type', '').startswith('application/pdf')


def test_pdf_context_pick_many_keeps_zero_and_deep_scan_finds_fields():
    from report_pdf import build_pdf_context

    plan = {
        'summary': {
            '灌溉需水_mm': 0,  # must not turn into —
            '肥料比例_N_P2O5_K2O': '1:0:0',
        },
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            # provide irrigation deep path
            '水分管理': {'growth_stage_water': {'total_irrigation_mm': 0}},
        },
        'recommendations': {
            # put fertilizer ratio deep path values
            'fertilizer_plan': {
                'N_P_K_比': '1:0:0',
                '比例': {'基施': 0, '分蘖肥': 0.5, '穗肥': 0.5},
                '总量': {'N': 0, 'P2O5': 0, 'K2O': 0},
            }
        }
    }

    ctx = build_pdf_context(plan)
    # Find the water section rows
    water_sec = next((s for s in ctx['sections'] if s.get('title') == '六、水分管理与环境指标'), None)
    assert water_sec is not None
    rows = dict(water_sec['rows'])
    assert rows.get('全季灌溉需水合计 (mm)') == 0

    # Find the top ratio notice row and ensure it contains the 0-valued phase ratio not blank
    top_notice = next((s for s in ctx['sections'] if s.get('title') == '施肥比例说明（置顶）'), None)
    assert top_notice is not None
    notice_val = top_notice['rows'][0][1]
    assert '1:0:0' in str(notice_val)
    assert '阶段分配' in str(notice_val)


def test_pdf_fixups_rain_total_deep_scan_and_accumulation():
    from plan_normalization import normalize_for_pdf

    # Case A: accumulated from tables['气象数据'] list
    plan_a = {
        'summary': {},
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            '群体特征': {},
            '气象数据': [
                {'date': '2026-01-01', 'rain_mm': 1.2},
                {'date': '2026-01-02', 'rain_sum': 0.8},
            ]
        },
        'recommendations': {}
    }
    normalize_for_pdf(plan_a)
    assert plan_a['summary']['weather_digest']['rain_total_mm'] == pytest.approx(2.0)

    # Case B: deep scan finds rain_sum somewhere nested
    plan_b = {
        'summary': {},
        'tables': {'基准信息': {}, '播种信息': {}, '生育进程': {}},
        'recommendations': {'external_data_placeholders': {'weather': {'rain_sum': 3.3}}}
    }
    normalize_for_pdf(plan_b)
    assert plan_b['summary']['weather_digest']['rain_total_mm'] == pytest.approx(3.3)


def test_pdf_fixups_write_back_required_fields():
    from plan_normalization import normalize_for_pdf

    plan = {
        'summary': {
            'weather_digest': {'rain_total_mm': 10.0},
        },
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            '水分管理': {'growth_stage_water': {'total_irrigation_mm': 5.0}},
            # provide plant protection as wrong type to force normalization
            '植物保护': None,
        },
        'recommendations': {
            'environment': {},
        },
        'environment_metrics': {
            'water_use_efficiency_kg_grain_per_mm_ha': 1.23,
        },
        'yield_derivation_detail': {
            'stress_loss_pct': 12.5,
        }
    }

    normalize_for_pdf(plan)

    assert plan['summary']['weather_digest']['rain_total_mm'] == pytest.approx(10.0)
    assert plan['recommendations']['environment']['total_water_mm'] == pytest.approx(15.0)
    assert plan['recommendations']['environment']['water_use_efficiency_kg_grain_per_mm_ha'] == pytest.approx(1.23)
    assert plan['yield_derivation_detail']['应激损失_百分比'] == pytest.approx(12.5)
    assert isinstance(plan['tables']['植物保护'], dict)


def test_pdf_fixups_stress_loss_from_yield_factor_fallback():
    from plan_normalization import normalize_for_pdf

    plan = {
        'summary': {
            'weather_digest': {'rain_total_mm': 0.0},
        },
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
        },
        'recommendations': {
            'fertilizer_strategy': {
                'yield_factor': 0.8,
            }
        }
    }

    normalize_for_pdf(plan)
    assert plan['yield_derivation_detail']['应激损失_百分比'] == pytest.approx((1 - 0.8) * 100)


def test_normalize_for_pdf_module_importable_and_writes_environment():
    from plan_normalization import normalize_for_pdf

    plan = {
        'summary': {'weather_digest': {'rain_total_mm': 2.0}},
        'tables': {'水分管理': {'growth_stage_water': {'total_irrigation_mm': 3.0}}},
        'recommendations': {},
    }

    normalize_for_pdf(plan)
    assert plan['recommendations']['environment']['total_water_mm'] == pytest.approx(5.0)
