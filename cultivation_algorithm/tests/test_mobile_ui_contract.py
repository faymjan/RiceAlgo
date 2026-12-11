from pathlib import Path


def test_mobile_layout_stacks_form_and_result_without_fixed_sidebar_width():
    page = (Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")

    assert "@media (max-width: 767px)" in page
    assert "#app > main { display: block !important;" in page
    assert "#app > main > aside.w-\\[480px\\]" in page
    assert "width: 100% !important;" in page
    assert "overflow-x: hidden !important;" in page
