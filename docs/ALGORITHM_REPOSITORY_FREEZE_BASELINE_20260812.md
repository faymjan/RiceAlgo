# Algorithm Repository Freeze Baseline — 2026-08-12

## Freeze identity

- Repository: `faymjan/rice-algorithms`
- Branch: `main`
- Initial checkpoint: `a472ba443b29443dd9a78b07216fc38867ff8686`
- Frozen code HEAD before this manifest: `6d9d3f759aa444dd57954ecf968e9b34b381778c`
- Final HEAD: the commit containing this manifest. Resolve it with `git log -1 --format=%H -- docs/ALGORITHM_REPOSITORY_FREEZE_BASELINE_20260812.md`; the post-push governance report records and verifies the exact SHA against `origin/main`.
- Remote policy: fetch before every push; push only with `behind=0`; no merge, rebase, amend, or force push was used.
- Worktree target: `CLEAN` after the manifest commit.

This baseline freezes repository engineering state. It does not claim new agronomic or device-level scientific validation.

## Recovery and governance result

- Recovery snapshot: `PASS` at ignored path `.runtime/private/worktree_governance_20260812/`.
- Original audit scope: 40 tracked-status entries and 13 untracked files.
- Governance matrix: 53 rows in `WORKTREE_GOVERNANCE_MATRIX.csv` and its Markdown rendering.
- Classification: 53 `A_KEEP_AND_COMMIT`; 0 local-only; 0 ignore-required among the original files; 0 safe-generated deletions; 0 blocked.
- Three tracked-status entries were byte-identical to HEAD and cleared through index refresh; they required no content commit.
- Original untracked recovery ZIP: 13/13 members verified readable with a recorded SHA-256.
- Secret scan: no credential, token, private key, or private absolute asset path was found in committed changes.
- Local-only allowlist: none.
- Safe deletions: none.
- Governance-only ignore rule: `.runtime/private/`, used for private recovery material and never for runtime code or tracked files.

## Commits in this governance freeze

| Commit | Logical group | Purpose |
|---|---|---|
| `79e04edd11c24b131283b2f228664df7c57158d7` | SAT-A | Satellite crop/agronomy routing and public contracts |
| `6e3695f770147e229587ef8554656ac8a23586d3` | SAT-F | Satellite prescription service and DJI kg/mu integration |
| `6701f1d61e0ff31e373c3df45a103057882699e2` | SAT-C | Satellite task metadata quality and persistence lifecycle |
| `3eb9febac87fe388970c61cebcd28709dc7b9860` | SAT-B/E | Satellite auto-imagery, STAC tooling, API, and web/geocoder contracts |
| `2960a842057aa4729c035acadbc597f31d711477` | MS-A/B | Multispectral execution and bounded USER_RANGE policy |
| `38c3cd2f3201bc9ea6e588a3e724701241625e64` | MS-C | Multispectral machine raster, transform, and no-shift behavior |
| `c3da3a28dd750d2260d4f6f9d404c01f5949d161` | MS-B/C/D/F | Multispectral prescription, diagnosis, fallback, and DJI integration |
| `6080017eb5a9a370af4e29c5e9068d264b04683f` | MS-E/F/G | Multispectral API, upload/progress/download, web, and guidance |
| `6d9d3f759aa444dd57954ecf968e9b34b381778c` | RGB test compatibility | Align legacy test doubles with the frozen machine-export boundary |

Exact row-level file ownership, evidence, and action are recorded in the governance matrix. The manifest, matrix, root guidance, and private-snapshot ignore rule form the final documentation group.

## Lightweight regression baseline

Heavy real assets, external-provider jobs, physical device import, OCR batches, and Agent E2E were excluded. Small synthetic fixtures and the repository's 10.42 MiB multispectral golden were allowed.

| Package | Command | Collected | Passed | Failed | Skipped | Deselected | Warnings |
|---|---|---:|---:|---:|---:|---:|---:|
| RGB fertilizer | `python -m pytest tests -q` | 78 | 70 | 0 | 8 | 0 | 2 |
| UAV multispectral fertilizer | `python -m pytest tests -q -m "not slow"` | 160 | 157 | 0 | 1 | 2 | 12 |
| Satellite fertilizer | `python -m pytest tests -q` | 265 | 265 | 0 | 0 | 0 | 2 |
| Cultivation algorithm | `python -m pytest tests -q` | 170 | 170 | 0 | 0 | 0 | 0 |
| Phenology interface/package | `python -m pytest tests -q` | 13 | 12 | 0 | 1 | 0 | 0 |
| **Total** |  | **686** | **674** | **0** | **10** | **2** | **16** |

The RGB skips are the repository's default `slow`/`raster_io` exclusions. Multispectral deselected two `slow` boundary-comparison tests; its single skip requires the in-memory progress backend while the active backend is Redis. Phenology skipped the exact 宜兴-2000 comparison because the provider-owned weather CSV is absent; interface, validation, manifest, health, and local Java-wrapper tests passed.

## Three-fertilizer DJI contract

Status: `PASS` / `UNIFIED_KG_PER_MU` for RGB, UAV multispectral, and Satellite.

- Machine value semantics: fertilizer product `kg/mu`.
- Raster: one band, `float32`, `NODATA=-9999.0`.
- Package layout: `DJI/RX` with fail-closed TIFF/TFW/PRJ and CRC validation.
- CRS handling: true reprojection; metadata-only relabeling is rejected.
- RGB and multispectral convert product `kg/ha` to `kg/mu` exactly once at the machine boundary.
- Satellite canonical machine rate remains product `kg/mu` without double conversion.
- Legacy jin/mu fields are compatibility inputs only and are not the canonical machine unit.

The repository contract and synthetic validation do not prove acceptance by every DJI Agras model or firmware. Physical DJI import remains pending.

## Scientific and ownership boundaries

- No algorithm coefficients, crop science parameters, or phenology core science were changed during governance.
- Test success establishes engineering behavior and contract stability, not yield gain, fertilizer saving, or agronomic accuracy.
- M3M band mapping remains `UNRESOLVED`; no band order was guessed. The unresolved candidate remains ineligible for algorithm execution until authoritative mapping evidence is supplied.
- M3M source provenance and radiometric/reflectance calibration remain limited or unknown as recorded in the integration handoff.
- Phenology `maintenance_owner=EXTERNAL_PROVIDER` and `scientific_validation_owner=EXTERNAL_PROVIDER`. This repository owns only its interface, I/O validation, error handling, packaging, and Agent integration boundary.
- External weather, STAC, map/geocoder, storage, Redis, and DJI services retain their documented availability and credential dependencies.

## Validation deliberately not performed

- 927 MiB RGB real run: not run.
- 963 MiB DJI M3M real run: not run.
- Real satellite external/STAC task: not run.
- DJI physical import: not run.
- 13-image OCR batch: not run.
- Five-algorithm Agent E2E: not run; it belongs to the separate `FIVE_ALGORITHMS_RAG_SAFETY_END_TO_END` task.
- `E:\A-PL\rice_agent_system`: not touched.

## Rules for future development

1. Start work only from a fetched branch with `behind=0`; stop on divergence rather than auto-merging or rebasing.
2. Keep each task in a coherent logical group with targeted tests, exact-path or exact-hunk staging, cached diff review, and secret scan.
3. Never use broad staging or destructive cleanup to resolve a mixed worktree. Preserve user work before classification.
4. Keep real imagery, credentials, recovery snapshots, caches, and machine-local paths out of Git.
5. Preserve the three-fertilizer machine contract unless a separately approved migration updates code, tests, documentation, and downstream consumers together.
6. Do not infer M3M band order. Require authoritative metadata or a traceable mapping declaration.
7. Treat phenology scientific changes as provider-owned; repository work must stay at the integration boundary unless ownership is explicitly reassigned.
8. Re-run the five-package lightweight baseline before publishing cross-package changes. Run heavy/provider/device validation only under a separately authorized task.
