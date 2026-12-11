# Rice Algorithms workspace governance

## Fixed roots

| Setting | Required location |
| --- | --- |
| `CANONICAL_ROOT` | `E:\\A-PL\\rice-algorithms` |
| `GIT_WORKTREE_ROOT` | `E:\\A-PL\\.rice-algorithms-worktrees` |
| `RUNTIME_ROOT` | `E:\\A-PL\\rice-algorithms\\.runtime` |
| `ASSET_ROOT` | `E:\\A-PL\\rice-algorithm-assets` |
| `REAL_DATA_ROOT` | `E:\\A-PL\\RemoteTIFF` |

`E:\\A-PL\\rice-algorithms` is the only canonical Rice Algorithms source repository.
`NON_ALGORITHM_PROJECTS_OUT_OF_SCOPE=YES`.
`NEW_ALGORITHM_ROOT_SIBLING_CREATION=FORBIDDEN`.

## Worktrees

Create every linked Git worktree under `GIT_WORKTREE_ROOT`. Use `git worktree add`,
`git worktree move`, and `git worktree remove`; never move or delete a linked
worktree with Explorer or ordinary filesystem commands.

Do not move an active worktree until it is clean, has no running process, has no
active absolute-path dependency, and the move cannot disrupt a runtime. Do not
remove a worktree unless it is clean, contains no untracked or unique evidence,
has no running process, and its HEAD is reachable from and in `origin/main`.

## Runtime, assets, and data

Non-Git runtime material belongs beneath `RUNTIME_ROOT` in one of `acceptance`,
`audit`, `temp`, `outputs`, `cache`, or `logs`. Move it only after checking active
processes, path dependencies, provenance, and uniqueness.

Keep large algorithm assets outside Git at `ASSET_ROOT`. Keep original UAV/raster
data outside Git at `REAL_DATA_ROOT`; `RemoteTIFF` must never be added to the
source repository. A future archive decision for `E:\\A-PL\\SAT image rice`
requires evidence that it is not active and is duplicated or otherwise retained.

## Safety rules

Never reset, stash, restore, or clean user work in the canonical checkout.
Preserve dirty README and concurrent Satellite work. Do not create permanent
algorithm root siblings such as `rice-algorithms-runtime-*`, `cultivation-*`,
`rgb-*`, or `satellite-*`.
