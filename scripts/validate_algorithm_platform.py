"""Static production topology and release-contract gates."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

import yaml


REPOSITORY = Path(__file__).resolve().parents[1]
COMPOSE = REPOSITORY / "docker-compose.algorithm-platform.production.yml"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def validate() -> dict[str, str]:
    document: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    services = document["services"]
    required = {
        "gateway", "cultivation", "rgb", "m3m", "m3m-worker", "satellite",
        "satellite-worker", "phenology", "artifact-retention", "redis", "minio", "minio-init",
    }
    _require(required <= set(services), "production Compose is missing required services")

    published = {name: service.get("ports") for name, service in services.items() if service.get("ports")}
    _require(set(published) == {"gateway"}, f"internal services expose host ports: {sorted(published)}")
    _require(all(str(value).startswith("127.0.0.1:") for value in published["gateway"]), "gateway must bind loopback by default")
    _require(document["networks"]["internal"].get("internal") is True, "internal network must be isolated")
    _require(services["satellite"]["networks"] == ["internal", "provider-egress"], "satellite egress topology drift")
    _require(services["satellite-worker"]["networks"] == ["internal", "provider-egress"], "satellite worker egress topology drift")
    for name in ("cultivation", "rgb", "m3m", "m3m-worker", "phenology", "artifact-retention", "redis", "minio", "minio-init"):
        _require("provider-egress" not in services[name]["networks"], f"{name} has unnecessary provider egress")

    gateway_env = services["gateway"]["environment"]
    _require(gateway_env["PLATFORM_GLOBAL_HEAVY_CONCURRENCY"] == "1", "global heavy admission must remain one")
    _require("platform-metadata:/var/lib/rice-platform" in services["gateway"]["volumes"], "durable metadata volume missing")
    _require("platform-staging:/srv/rice-platform/assets" in services["gateway"]["volumes"], "asset staging volume missing")
    for secret_name in (
        "SMART_RICE_PLATFORM_API_KEY", "RICE_AGENT_PLATFORM_API_KEY", "INTERNAL_ALGORITHM_API_KEY",
        "ARTIFACT_STORAGE_ACCESS_KEY", "ARTIFACT_STORAGE_SECRET_KEY",
    ):
        value = str(gateway_env[secret_name])
        _require(value.startswith("${") and ":?" in value, f"{secret_name} must be required runtime injection")
    for digest_name in (
        "PLATFORM_GATEWAY_IMAGE_DIGEST", "CULTIVATION_IMAGE_DIGEST", "RGB_IMAGE_DIGEST",
        "M3M_IMAGE_DIGEST", "SATELLITE_IMAGE_DIGEST", "PHENOLOGY_ADAPTER_IMAGE_DIGEST",
    ):
        _require(digest_name in gateway_env, f"{digest_name} release identity missing")

    for name in ("rgb", "m3m", "m3m-worker", "satellite", "satellite-worker"):
        volumes = services[name].get("volumes") or []
        _require(any(str(value).startswith("raster-temp:/srv/rice-algorithms/temp") for value in volumes), f"{name} uses overlay temp")
        _require(str(services[name]["environment"]["SMART_RASTER_TEMP_ROOT"]).startswith("/srv/rice-algorithms/temp"), f"{name} temp root drift")
    _require("--appendonly" in services["redis"]["command"], "Redis AOF durability missing")
    _require("artifact-data:/data" in services["minio"]["volumes"], "artifact object volume missing")
    retention = services["artifact-retention"]
    _require("platform-metadata:/var/lib/rice-platform" in retention["volumes"], "retention metadata volume missing")
    _require("algorithm_runtime.artifact_retention" in " ".join(retention["command"]), "retention executor missing")
    for worker in ("m3m-worker", "satellite-worker"):
        _require("redis.from_url" in " ".join(services[worker]["healthcheck"]["test"]), f"{worker} inherited API healthcheck")

    compose_text = COMPOSE.read_text(encoding="utf-8")
    _require("ALGORITHM_PLATFORM_PYTHON_IMAGE:?" in compose_text, "production base image is not mandatory")
    dockerfiles = {
        "gateway": "algorithm_hub/Dockerfile",
        "cultivation": "cultivation_algorithm/Dockerfile.production",
        "rgb": "rgb_fertilizer/Dockerfile.production",
        "m3m": "uav_multispectral_fertilizer/Dockerfile.production",
        "satellite": "satellite_fertilizer/Dockerfile.production",
        "phenology": "rice_phenology_algorithm/Dockerfile.production",
    }
    for service, relative in dockerfiles.items():
        text = (REPOSITORY / relative).read_text(encoding="utf-8")
        for marker in (
            "org.opencontainers.image.revision", "org.opencontainers.image.version",
            "ALGORITHM_GIT_COMMIT=${GIT_COMMIT}", "HEALTHCHECK", "USER 10001",
        ):
            _require(marker in text, f"{service} image is missing {marker}")

    identity_overrides = {
        "cultivation": (
            "COPY --from=packaging /algorithm_runtime/runtime_identity.py "
            "/opt/rice-algorithms/algorithm_runtime/runtime_identity.py"
        ),
        "m3m": (
            "COPY --from=packaging /algorithm_runtime/runtime_identity.py "
            "/app/algorithm_runtime/runtime_identity.py"
        ),
        "satellite": (
            "COPY --from=packaging /algorithm_runtime/runtime_identity.py "
            "/app/algorithm_runtime/runtime_identity.py"
        ),
    }
    for service, identity_override in identity_overrides.items():
        text = (REPOSITORY / dockerfiles[service]).read_text(encoding="utf-8")
        _require(
            identity_override in text,
            f"{service} image is missing the packaging-governed build identity wrapper",
        )
    runtime_identity = (REPOSITORY / "algorithm_runtime/runtime_identity.py").read_text(encoding="utf-8")
    _require(
        'os.environ.get("ALGORITHM_GIT_COMMIT", "").strip()' in runtime_identity,
        "packaging runtime identity does not consume the immutable source build argument",
    )
    _require(
        '"algorithm_commit": head' in runtime_identity,
        "packaging runtime identity does not expose the canonical algorithm commit",
    )
    workflow = (REPOSITORY / ".github/workflows/algorithm-platform.yml").read_text(encoding="utf-8")
    _require(
        "build-contexts: |\n            packaging=." in workflow,
        "container build CI does not supply the packaging identity context",
    )

    return {
        "PRODUCTION_COMPOSE_GATE": "PASS",
        "PRODUCTION_TOPOLOGY_GATE": "PASS",
        "PRODUCTION_TEMP_VOLUME_GATE": "PASS",
        "ALGORITHM_INTERNAL_SERVICE_PUBLIC_EXPOSURE_COUNT": "0",
        "MULTI_INSTANCE_RESOURCE_COORDINATION_GATE": "PASS_SINGLE_GATEWAY_TOPOLOGY",
        "CONTAINER_OVERLAY_HEAVY_TEMP": "NO",
        "BUILD_TIME_SOURCE_IDENTITY_GATE": "PASS",
    }


def main() -> int:
    for key, value in validate().items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"PLATFORM_STATIC_VALIDATION=FAIL:{type(exc).__name__}:{exc}", file=sys.stderr)
        raise
