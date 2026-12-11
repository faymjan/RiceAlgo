# Algorithm Platform Backup and Restore

## Backup scope

Back up `platform-metadata`, MinIO `artifact-data`, Redis AOF when active tasks must survive, non-secret provider configuration and the release/digest inventory. Do not back up `raster-temp` or `platform-staging`; they are disposable. Algorithm source is recovered from Git and immutable images.

## Consistent backup

1. quiesce new submissions at ingress;
2. wait for jobs to become terminal or record all in-flight downstream IDs;
3. create a non-overwriting SQLite online backup for `jobs.sqlite3` including release/artifact metadata:

   ```bash
   python scripts/backup_platform_metadata.py --output /backup/rice-platform/jobs-YYYYMMDD.sqlite3
   ```

   The command uses SQLite's online backup API and runs `PRAGMA integrity_check` on the copy;
4. snapshot/version the MinIO volume and verify object checksums;
5. run `redis-cli SAVE` or snapshot the AOF volume after queue quiescence;
6. store a manifest containing platform release, git commit, image digests, backup time and hashes outside the platform host.

## Restore drill

1. restore copies into an isolated network and never over the active volumes;
2. start Redis and MinIO, then Gateway with the restored metadata;
3. call `/ready` and `/version`;
4. query known terminal job/result IDs and download at least one artifact;
5. compare stored and downloaded SHA-256;
6. inspect every restored nonterminal job: resume only one with a valid downstream task ID; otherwise require the honest restart failure state;
7. switch ingress only after the manifest and smoke gates pass.

The automated store test creates an online backup, opens the copy with a fresh `PlatformJobStore` instance and verifies a terminal result remains readable. Production operators must additionally perform a real volume/object restore drill before go-live.

After restore, run `python -m algorithm_runtime.artifact_retention --dry-run` before enabling the scheduled purge. Verify that the listed expiration set matches policy, then enable the non-dry-run singleton only after artifact checksum smoke passes.
