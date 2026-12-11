from pathlib import Path


def test_web_index_reads_async_artifact_urls_from_progress_result_payload():
    html = Path(__file__).resolve().parents[1] / "web" / "index.html"
    text = html.read_text(encoding="utf-8")

    assert "if (!data.pdf_download_url || !data.json_result_url || !data.report_id)" in text
    assert "report_id: data.report_id" in text
    assert "pdf_download_url: data.pdf_download_url" in text
    assert "json_result_url: data.json_result_url" in text
    assert "const artifacts = await fetchTaskArtifacts(taskPayload);" not in text
