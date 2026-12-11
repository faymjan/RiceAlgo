# Worktree Governance Matrix — 2026-08-12

This matrix audits the original 40 tracked-status entries and 13 untracked files captured at HEAD `a472ba443b29443dd9a78b07216fc38867ff8686`. The authoritative row-level data is in `WORKTREE_GOVERNANCE_MATRIX.csv`.

## Classification result

| Classification | Rows | Decision |
|---|---:|---|
| `A_KEEP_AND_COMMIT` | 53 | Version as tested engineering work; three rows are content-identical tracked files retained at HEAD after index refresh. |
| `B_LOCAL_ONLY_KEEP_UNTRACKED` | 0 | None. |
| `C_IGNORE_PATTERN_REQUIRED` | 0 | None among the original 53; `.runtime/private/` was added solely for the required governance recovery snapshot. |
| `D_SAFE_GENERATED_DELETE` | 0 | None. |
| `E_NEEDS_REVIEW_BLOCKED` | 0 | None after runtime/test/secret review. |

## Evidence and constraints

- Recovery snapshot: PASS; 13/13 untracked files are present in the verified ZIP.
- Secret scan: no private key, API token, credential, or private absolute asset path found. Example keys are empty and STAC endpoints are public defaults.
- Syntax: 44 dirty Python files passed `py_compile` before the governance-only compatibility fix; affected files passed again after the fix.
- Satellite: 265 passed, 0 failed.
- UAV multispectral: 159 passed, 1 explicit Redis-backend conditional skip, 0 failed.
- The opt-in `tools/real_stac_e2e.py` was compiled but not executed because real provider tasks are outside this freeze.
- No cache/output item qualifies for deletion. No local-only allowlist is needed.
- M3M band mapping remains unresolved; no band mapping was guessed or changed.
- DJI machine output remains float32, one band, `NODATA=-9999`, product kg/mu, true reprojection, and fail-closed RX packaging.

## Per-file decisions

| Path | State | Domain | Summary | Runtime | Tests | Sensitive | Secret | Test status | Classification | Action | Group | Confidence | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `README.md` | M | docs | Localhost and STAC launch guidance | no | no | no | false | reviewed | A | Freeze-doc commit | DOC-FREEZE | high | Operational Windows path only |
| `satellite_fertilizer/.env.example` | M | Satellite config | Safe STAC/persistence examples | yes | yes | yes | false | 265 passed | A | Commit | SAT-BE | high | Empty AMAP key |
| `satellite_fertilizer/agronomy_config.py` | M | Satellite agronomy | Sparse estimator/smoothing slots | yes | yes | no | false | 39/265 passed | A | Commit | SAT-A | high | No governance-time coefficient change |
| `satellite_fertilizer/api_rx.py` | M | Satellite API | Strict auto-RX and source bundle | yes | yes | yes | false | 113/265 passed | A | Commit | SAT-BE | high | Diagnostics excluded from machine ZIP |
| `satellite_fertilizer/config.py` | stat-only | Satellite config | Blob equals HEAD | yes | yes | yes | false | 265 passed | A | Retain HEAD | INDEX-REFRESH | high | No staged delta |
| `satellite_fertilizer/crops.py` | stat-only | Satellite crop | Blob equals HEAD | yes | yes | no | false | 265 passed | A | Retain HEAD | INDEX-REFRESH | high | No staged delta |
| `satellite_fertilizer/prescription_service.py` | M | Satellite RX | Baseline trace and DJI validation | yes | yes | yes | false | 53/265 passed | A | Commit | SAT-F | high | Shared unit helpers |
| `satellite_fertilizer/processing.py` | stat-only | Satellite kernel | Blob equals HEAD | yes | yes | no | false | 265 passed | A | Retain HEAD | INDEX-REFRESH | high | No staged delta |
| `satellite_fertilizer/rx_request_normalizer.py` | M | Satellite contract | Strict enums | yes | yes | yes | false | 39/265 passed | A | Commit | SAT-A | high | Fail closed |
| `satellite_fertilizer/rx_service.py` | M | Satellite STAC | AOI/cloud/scene/source validation | yes | yes | yes | false | 113/265 passed | A | Commit | SAT-BE | high | No real provider run |
| `satellite_fertilizer/tasks.py` | M | Satellite tasks | Artifact readiness and persistence | yes | yes | yes | false | 15/265 passed | A | Commit | SAT-C | high | Completion is fail closed |
| `satellite_fertilizer/tests/test_crop_config_routing.py` | M | Satellite test | Strict routing coverage | no | yes | no | false | passed | A | Commit | SAT-A | high | Synthetic |
| `satellite_fertilizer/tests/test_dji_prescription_contract.py` | M | Satellite test | Service kg/mu integration | no | yes | no | false | passed | A | Commit | SAT-F | high | RX package covered |
| `satellite_fertilizer/tests/test_prescription_error_paths.py` | M | Satellite test | Band/STAC errors | no | yes | no | false | passed | A | Commit | SAT-BE | high | Mocked provider |
| `satellite_fertilizer/tests/test_public_api_contracts.py` | M | Satellite test | Public region signature | no | yes | no | false | passed | A | Commit | SAT-A | high | Signature guard |
| `satellite_fertilizer/tests/test_tasks_metadata_quality_trace.py` | M | Satellite test | Quality/persistence lifecycle | no | yes | no | false | passed | A | Commit | SAT-C | high | Synthetic |
| `satellite_fertilizer/tests/test_web_index_geocoder_assets.py` | M | Satellite test | Coordinate-first locator | no | yes | no | false | passed | A | Commit | SAT-BE | high | No key embedded |
| `satellite_fertilizer/web/index.html` | M | Satellite Web | Auto-source and locator UX | yes | yes | yes | false | passed | A | Commit | SAT-BE | high | JS contract tested |
| `satellite_fertilizer/web_app.py` | M | Satellite Web/API | Routing/download/upload wiring | yes | yes | yes | false | passed | A | Commit | SAT-BE | high | Path security tested |
| `uav_multispectral_fertilizer/file_utils.py` | M | UAV raster | Nearest/nodata/sidecar/ZIP hardening | yes | yes | yes | false | 9/159 passed | A | Commit | MS-C | high | Machine float32/-9999 |
| `uav_multispectral_fertilizer/ms-ReadMe.md` | M | UAV docs | Upload limits/chunking | no | yes | no | false | reviewed | A | Commit | MS-EG | high | No real path |
| `uav_multispectral_fertilizer/prescription_service.py` | M | UAV service | Stage/USER_RANGE/diagnosis/DJI | yes | yes | yes | false | 19/159 passed | A | Commit | MS-BDF | high | DJI now derives from persisted internal TIFF |
| `uav_multispectral_fertilizer/tests/test_api_routes_contract.py` | M | UAV test | Safe fixture availability | no | yes | no | false | passed | A | Commit | MS-EG | high | Explicit skip |
| `uav_multispectral_fertilizer/tests/test_compare_boundaries.py` | M | UAV test | Canonical fixture helper | no | yes | no | false | passed | A | Commit | MS-BDF | high | No private path |
| `uav_multispectral_fertilizer/tests/test_download_pack_prescription_machine.py` | M | UAV test | Fail-closed machine ZIP | no | yes | yes | false | passed | A | Commit | MS-EG | high | Rejects legacy unit name |
| `uav_multispectral_fertilizer/tests/test_fast_mode.py` | M | UAV test | FAST_MODE contract | no | yes | no | false | passed | A | Commit | MS-BDF | high | Synthetic |
| `uav_multispectral_fertilizer/tests/test_manual_ranges_fallback.py` | M | UAV test | Manual fallback | no | yes | no | false | passed | A | Commit | MS-BDF | high | Compatibility only |
| `uav_multispectral_fertilizer/tests/test_metadata_diagnosis.py` | M | UAV test | kg/mu metadata layers | no | yes | no | false | passed | A | Commit | MS-BDF | high | Stale unit assertion corrected |
| `uav_multispectral_fertilizer/tests/test_multispectral_diagnosis_api.py` | M | UAV test | Diagnosis API fixture guard | no | yes | no | false | passed | A | Commit | MS-EG | high | Explicit skip |
| `uav_multispectral_fertilizer/tests/test_overlay_crop_mask_fallback.py` | M | UAV test | Mask fallback/writer adapter | no | yes | no | false | passed | A | Commit | MS-BDF | high | Real CRS in test double |
| `uav_multispectral_fertilizer/tests/test_pack_info_enables_download_all.py` | M | UAV test | On-demand package URL | no | yes | no | false | passed | A | Commit | MS-EG | high | Synthetic |
| `uav_multispectral_fertilizer/tests/test_preview_prescription.py` | M | UAV test | Preview bounds | no | yes | no | false | passed | A | Commit | MS-BDF | high | Synthetic |
| `uav_multispectral_fertilizer/tests/test_progress_persistence.py` | M | UAV test | Backend-aware progress | no | yes | yes | false | 1 conditional skip | A | Commit | MS-EG | high | Redis production path preserved |
| `uav_multispectral_fertilizer/tests/test_skip_classification.py` | M | UAV test | Continuous execution path | no | yes | no | false | passed | A | Commit | MS-BDF | high | Verifies conversion gate |
| `uav_multispectral_fertilizer/tests/test_start_prescription_multifiles.py` | M | UAV test | Merge/enqueue flow | no | yes | yes | false | passed | A | Commit | MS-EG | high | Small in-memory inputs |
| `uav_multispectral_fertilizer/tests/test_start_prescription_path_contract.py` | M | UAV test | Whitelisted path flow | no | yes | yes | false | passed | A | Commit | MS-EG | high | Security coverage |
| `uav_multispectral_fertilizer/tests/test_transform_resample_no_shift.py` | M | UAV test | No-shift sidecars | no | yes | yes | false | passed | A | Commit | MS-C | high | Reprojection guard |
| `uav_multispectral_fertilizer/tests/test_upload_chunked_limit.py` | M | UAV test | 2 GiB/chunking | no | yes | yes | false | passed | A | Commit | MS-EG | high | Virtual streams only |
| `uav_multispectral_fertilizer/web/index.html` | M | UAV Web | USER_RANGE kg/mu UX | yes | yes | yes | false | passed | A | Commit | MS-EG | high | Jin/mu legacy input only |
| `uav_multispectral_fertilizer/web_app.py` | M | UAV Web/API | Dose/upload/path/progress flows | yes | yes | yes | false | passed | A | Commit | MS-EG | high | Security contracts tested |
| `satellite_fertilizer/tests/test_auto_rx_source_imagery_bundle.py` | ?? | Satellite test | Auto-source and sanitization | no | yes | yes | false | passed | A | Add | SAT-BE | high | No provider call |
| `satellite_fertilizer/tools/real_stac_e2e.py` | ?? | Satellite tool | Opt-in STAC E2E diagnostics | no | no | yes | false | compiled only | A | Add | SAT-BE | high | Heavy execution deferred |
| `uav_multispectral_fertilizer/.env.example` | ?? | UAV config | 2 GiB safe default | yes | yes | yes | false | passed | A | Add | MS-EG | high | No credentials |
| `uav_multispectral_fertilizer/execution_policy.py` | ?? | UAV policy | Stage bounds/USER_RANGE/units | yes | yes | yes | false | 30/159 passed | A | Add | MS-A | high | Explicit unit boundary |
| `uav_multispectral_fertilizer/tests/real_data.py` | ?? | UAV helper | Repository-relative fixture paths | no | yes | no | false | passed | A | Add | MS-BDF | high | No asset copied |
| `uav_multispectral_fertilizer/tests/test_dji_machine_unit_adapter.py` | ?? | UAV test | Divide-by-15/nodata | no | yes | no | false | passed | A | Add | MS-A | high | Pixelwise contract |
| `uav_multispectral_fertilizer/tests/test_integration_error_contract.py` | ?? | UAV test | AOI/error mapping | no | yes | yes | false | passed | A | Add | MS-BDF | high | Canonical fixture |
| `uav_multispectral_fertilizer/tests/test_machine_execution_raster.py` | ?? | UAV test | Nearest/nodata machine raster | no | yes | yes | false | passed | A | Add | MS-C | high | No interpolation |
| `uav_multispectral_fertilizer/tests/test_stage_bounded_execution_policy.py` | ?? | UAV test | Bounds/conservation | no | yes | no | false | passed | A | Add | MS-A | high | Synthetic |
| `uav_multispectral_fertilizer/tests/test_user_dose_range_api.py` | ?? | UAV test | API normalization/fail closed | no | yes | yes | false | passed | A | Add | MS-EG | high | Convert once |
| `uav_multispectral_fertilizer/tests/test_user_dose_range_policy.py` | ?? | UAV test | USER_RANGE mapping | no | yes | no | false | passed | A | Add | MS-A | high | Float32 endpoints |
| `uav_multispectral_fertilizer/tests/test_user_dose_range_service.py` | ?? | UAV test | Service machine/georef | no | yes | yes | false | passed | A | Add | MS-BDF | high | kg/mu and -9999 |
| `uav_multispectral_fertilizer/tests/test_user_dose_range_web_contract.py` | ?? | UAV test | Web kg/mu contract | no | yes | yes | false | passed | A | Add | MS-EG | high | JS syntax covered |

Full field values, including `likely_origin`, are retained in the CSV.
