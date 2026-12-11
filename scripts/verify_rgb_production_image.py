"""Fail-closed runtime gate for an isolated production RGB container."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import uuid


CANONICAL_FINGERPRINT = "2586822a05b52e2f5b87d4b9aaa8710fd2130e687701311c1658967de99f179b"
SCIENTIFIC_SOURCE = "e1276f97b17ef2a70b7eacb644f86cd0df568d00"
PACKAGING_LABEL = "org.opencontainers.image.smart-rice.packaging-revision"


def docker(*args: str) -> str:
    result = subprocess.run(["docker", *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def require(condition: bool, detail: str) -> None:
    if not condition:
        raise AssertionError(detail)


def endpoint(container: str, path: str) -> dict:
    data = docker("exec", container, "python", "-c", (
        "import json,urllib.request; "
        f"print(json.dumps(json.load(urllib.request.urlopen('http://127.0.0.1:18256{path}', timeout=5))))"
    ))
    response = json.loads(data)
    require(response.get("code") == 200 and isinstance(response.get("data"), dict), f"{path}: bad response")
    return response["data"]


def verify(image: str, packaging_commit: str) -> None:
    require(re.fullmatch(r"[0-9a-f]{40}", packaging_commit) is not None, "invalid packaging commit")
    metadata = json.loads(docker("image", "inspect", image))[0]
    config = metadata["Config"]
    labels = config.get("Labels") or {}
    require(metadata["Os"] == "linux" and metadata["Architecture"] == "amd64", "platform drift")
    require(config["User"] == "10001", "UID drift")
    require(config["WorkingDir"] == "/opt/rice-algorithms/rgb_fertilizer", "workdir drift")
    require(labels.get("org.opencontainers.image.revision") == SCIENTIFIC_SOURCE, "source label drift")
    require(labels.get(PACKAGING_LABEL) == packaging_commit, "packaging revision label drift")
    require(config.get("Healthcheck", {}).get("Test"), "Docker healthcheck missing")
    require("NOT_VERIFIABLE" not in json.dumps(metadata), "unverifiable image metadata")

    name = f"rgb-contract-{uuid.uuid4().hex[:12]}"
    docker("run", "--detach", "--name", name, "--network", "bridge", image)
    try:
        for _ in range(90):
            state = json.loads(docker("inspect", name))[0]["State"]
            require(state["Running"], "RGB container exited")
            if state["Health"]["Status"] == "healthy":
                break
            time.sleep(2)
        else:
            raise AssertionError("RGB Docker health timeout")
        docker("exec", name, "python", "-c", (
            "import os,pathlib; "
            "assert os.getuid()==10001; "
            "assert os.getcwd()=='/opt/rice-algorithms/rgb_fertilizer'; "
            "roots=[pathlib.Path('resources')/name for name in ('input','output','tmp')]; "
            "assert all(path.is_dir() and os.access(path,os.W_OK) for path in roots)"
        ))
        docker("exec", name, "curl", "--fail", "--silent", "--show-error", "http://127.0.0.1:18256/api/health")
        version = endpoint(name, "/api/version")
        manifest = endpoint(name, "/api/manifest")
        for path, data in (("version", version), ("manifest", manifest)):
            require(data.get("source_commit") == SCIENTIFIC_SOURCE, f"{path}: source commit drift")
            require(data.get("algorithm_commit") == SCIENTIFIC_SOURCE, f"{path}: algorithm commit drift")
            require(data.get("source_worktree_dirty") is False, f"{path}: dirty source")
            require(data.get("source_branch") == f"IMAGE_COMMIT:{SCIENTIFIC_SOURCE}",
                    f"{path}: immutable source reference drift")
            require("NOT_VERIFIABLE" not in json.dumps(data), f"{path}: unverifiable identity")
        require(manifest.get("manifest_contract_sha256") == CANONICAL_FINGERPRINT,
                "runtime manifest fingerprint differs from frozen canonical SHA")
        print("RGB_PRODUCTION_RUNTIME_GATE=PASS")
        print(f"RGB_RUNTIME_FINGERPRINT={CANONICAL_FINGERPRINT}")
        print(f"RGB_PACKAGING_REVISION={packaging_commit}")
    finally:
        docker("rm", "--force", name)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("--packaging-commit", required=True)
    args = parser.parse_args()
    verify(args.image, args.packaging_commit)


if __name__ == "__main__":
    main()
