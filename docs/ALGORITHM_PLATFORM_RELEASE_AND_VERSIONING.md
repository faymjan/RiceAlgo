# Algorithm Platform Release and Versioning

Three identities are deliberately separate:

- `tool_contract_version`: public envelope compatibility; currently `1`;
- `algorithm_version`: per-tool scientific/implementation version from the canonical manifest;
- `platform_release`: deployable Gateway/topology release, independent of Git branch names.

Every release record contains Platform release, repository commit, Gateway image digest, each service image digest, each tool algorithm commit and manifest fingerprint. Production images have OCI source/revision/version labels and inject the non-secret `ALGORITHM_GIT_COMMIT` build identity so runtime provenance remains verifiable even though `.git` is excluded. `GET /version` returns release/commit, Gateway digest, the `service_image_digests` map and per-tool algorithm version/fingerprint; `GET /algorithms` returns the same canonical manifest fingerprint plus its service runtime digest and routes. Production `/ready` fails until all six digests are present.

Release procedure:

1. merge normally to `main` after gates;
2. tag/assign a release without rewriting the accepted commit;
3. build once and promote immutable digests through environments;
4. inject the real runtime image digest;
5. verify `/version` against the release manifest;
6. retain the prior compatible image set for rollback.

Neither `main`, a local worktree SHA/path nor a developer machine path means “production”. Consumers discover runtime identity from the Platform API and may alert on an unapproved release, but must not infer it from filesystem location.
