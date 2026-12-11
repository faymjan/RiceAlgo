from __future__ import annotations

import json
from pathlib import Path

import pytest

import web_app
from algorithm_runtime.result_promotion import ResultPromotionPermissionDenied
from log_utils import close_output_file_handlers, setup_logger
from result_promotion import (
    RGB_REQUIRED_ARTIFACTS,
    promote_rgb_result_directory,
    rgb_result_storage_name,
)


PROVENANCE = {
    "algorithm_commit": "a" * 40,
    "manifest_contract_sha256": "b" * 64,
}


def _completed_rgb_staging(directory: Path) -> Path:
    directory.mkdir(parents=True)
    for name, contents in {
        "metadata.json": b'{"stats": {}}',
        "analysis_report_rgb.pdf": b"%PDF-test",
        "fertilizer_rgb.tif": b"II*\x00test",
        "prescription_machine.zip": b"PK\x03\x04test",
    }.items():
        (directory / name).write_bytes(contents)
    return directory


def test_unique_result_storage_id_and_two_jobs_same_second_no_collision(tmp_path):
    display_name = "nyygfx_20260912205556_rgb"
    task_a = "a" * 32
    task_b = "b" * 32
    assert rgb_result_storage_name(display_name, task_a) != rgb_result_storage_name(display_name, task_b)

    output_root = tmp_path / "output"
    source_a = _completed_rgb_staging(output_root / ".staging" / task_a / display_name)
    source_b = _completed_rgb_staging(output_root / ".staging" / task_b / display_name)
    result_a, promotion_a = promote_rgb_result_directory(
        source_a, output_root, task_a, {"output_dir": str(source_a)}, provenance=PROVENANCE
    )
    result_b, promotion_b = promote_rgb_result_directory(
        source_b, output_root, task_b, {"output_dir": str(source_b)}, provenance=PROVENANCE
    )

    assert promotion_a.destination != promotion_b.destination
    assert promotion_a.destination.is_dir()
    assert promotion_b.destination.is_dir()
    assert result_a["result_display_name"] == display_name
    assert result_b["result_display_name"] == display_name
    assert result_a["result_storage_id"] == task_a
    assert result_b["result_storage_id"] == task_b


def test_close_task_scoped_log_handler_before_promotion(tmp_path):
    staging = tmp_path / "staging" / "result"
    staging.mkdir(parents=True)
    logger = setup_logger(str(staging))

    assert close_output_file_handlers(str(staging)) == 1
    assert all(
        not (getattr(handler, "baseFilename", "") and str(staging) in handler.baseFilename)
        for handler in logger.handlers
    )


def test_result_not_success_on_promote_failure_and_staging_is_preserved(tmp_path, monkeypatch):
    task_id = "c" * 32
    output_root = tmp_path / "output"
    staging = _completed_rgb_staging(output_root / ".staging" / task_id / "nyygfx_20260912205556_rgb")
    tmp_dir = tmp_path / "task-progress"
    result = {"output_dir": str(staging), "required_artifacts": list(RGB_REQUIRED_ARTIFACTS)}

    monkeypatch.setattr(web_app, "DEFAULT_OUTPUT_ROOT", str(output_root))
    monkeypatch.setattr(web_app, "generate_prescription", lambda *args, **kwargs: result)
    monkeypatch.setattr(web_app, "close_output_file_handlers", lambda output_dir: 0)

    def reject_promotion(*args, **kwargs):
        raise ResultPromotionPermissionDenied("test ACL denial")

    monkeypatch.setattr(web_app, "promote_rgb_result_directory", reject_promotion)

    with pytest.raises(ResultPromotionPermissionDenied, match="RESULT_PROMOTION_PERMISSION_DENIED"):
        web_app._run_prescription_task(
            task_id=task_id,
            tif_path="not-used.tif",
            params={},
            tmp_dir=str(tmp_dir),
        )

    progress = json.loads((tmp_dir / "progress.json").read_text(encoding="utf-8"))
    assert progress["status"] == "error"
    assert progress["error_code"] == "RESULT_PROMOTION_PERMISSION_DENIED"
    assert progress["status"] != "success"
    assert staging.is_dir()
    assert (staging / "analysis_report_rgb.pdf").is_file()
