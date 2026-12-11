def test_render_pdf_rows_before_table_for_water_detail(monkeypatch, tmp_path):
    import report_pdf

    captured = {"elements": None}

    class FakeParagraph:
        def __init__(self, text, style=None):
            self.text = str(text)

        def __str__(self):
            return self.text

    class FakeSpacer:
        def __init__(self, width, height):
            self.width = width
            self.height = height

    class FakeTable:
        def __init__(self, data, colWidths=None):
            self.data = data
            self.colWidths = colWidths

        def setStyle(self, _style):
            return None

    class FakeDoc:
        def __init__(self, *args, **kwargs):
            pass

        def build(self, elements):
            captured["elements"] = elements

    monkeypatch.setattr(report_pdf, "_REPORTLAB_AVAILABLE", True)
    monkeypatch.setattr(report_pdf, "SimpleDocTemplate", FakeDoc)
    monkeypatch.setattr(report_pdf, "Paragraph", FakeParagraph)
    monkeypatch.setattr(report_pdf, "Spacer", FakeSpacer)
    monkeypatch.setattr(report_pdf, "Table", FakeTable)
    monkeypatch.setattr(report_pdf, "TableStyle", lambda styles: styles)

    context = {
        "title": "T",
        "sections": [
            {
                "title": "十、水分管理明细",
                "rows_before_table": True,
                "rows": [["总降雨 (mm)", "100.0"], ["WUE", "1.2"]],
                "table_rows": [["日期", "ETc", "irr_need"], ["05-15", "12.0", "15.0"]],
                "table_header": True,
            }
        ],
    }

    out = tmp_path / "o.pdf"
    report_pdf.render_pdf(context, out)

    tables = [e for e in (captured["elements"] or []) if isinstance(e, FakeTable)]
    assert len(tables) >= 2

    first_table_first_cell = str(tables[0].data[0][0])
    second_table_first_cell = str(tables[1].data[0][0])

    assert "总降雨" in first_table_first_cell
    assert "日期" in second_table_first_cell

    elements = captured["elements"] or []
    first_table_idx = next(i for i, e in enumerate(elements) if e is tables[0])
    second_table_idx = next(i for i, e in enumerate(elements) if e is tables[1])
    assert second_table_idx > first_table_idx
    assert any(isinstance(e, FakeSpacer) for e in elements[first_table_idx + 1:second_table_idx])


def test_build_pdf_context_water_detail_sets_rows_before_table_with_daily_rows():
    from report_pdf import build_pdf_context

    plan = {
        "summary": {"目标产量_kg每亩": 600, "rain_total_mm": 18.9},
        "tables": {
            "基准信息": {"latitude": 31.2, "longitude": 121.5},
            "播种信息": {},
            "生育进程": {},
            "群体指标": {},
            "肥料施用": {},
        },
        "recommendations": {
            "fertilizer_plan": {},
            "fertilizer_strategy": {},
            "environment": {},
            "water_management": {
                "daily": [
                    {"date": "2025-05-15", "ETc_mm": 12.5, "rain_mm": 0.2, "Re_mm": 0.2, "perc_mm": 4.0, "irr_need_mm": 16.3},
                    {"date": "2025-05-16", "ETc_mm": 9.3, "rain_mm": 11.4, "Re_mm": 8.0, "perc_mm": 4.0, "irr_need_mm": 5.3},
                ]
            },
        },
    }

    ctx = build_pdf_context(plan)
    sec10 = next(s for s in ctx["sections"] if s.get("title") == "十、水分管理明细")

    assert sec10.get("rows_before_table") is True
    assert isinstance(sec10.get("rows"), list) and len(sec10["rows"]) > 0
    assert isinstance(sec10.get("table_rows"), list) and len(sec10["table_rows"]) > 1

    rows_map = {k: v for k, v in sec10["rows"]}
    assert rows_map.get("逐日水分计算(前8天)") == "详见下方逐日明细表（前8天）。"

