from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_readme_is_single_official_integration_doc():
    readme = ROOT / "cultivate-README.md"
    assert readme.exists(), "cultivate-README.md should exist as the single official API guide"

    text = readme.read_text(encoding="utf-8")
    assert "POST /api/full-plan/pdf/save" in text
    assert "GET /api/progress/{task_id}" in text
    assert "GET /api/download/pdf/{report_id}" in text
    assert "GET /api/download/json/{report_id}" in text


def test_deprecated_markdown_docs_are_removed():
    assert not (ROOT / "api-minimal.md").exists()
    assert not (ROOT / "api-integration-guide.md").exists()


def test_readme_does_not_promote_compat_paths():
    text = (ROOT / "cultivate-README.md").read_text(encoding="utf-8")
    assert "/api/prescription/" not in text
    assert "/reports/" not in text

