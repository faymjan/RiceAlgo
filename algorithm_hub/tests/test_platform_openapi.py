from algorithm_hub.main import app
from algorithm_hub.platform_openapi import PUBLIC_PATHS, build_platform_openapi, validate_platform_openapi


def test_platform_openapi_is_self_contained_and_service_authenticated():
    document = build_platform_openapi(app)
    validate_platform_openapi(document)
    assert set(document["paths"]) == PUBLIC_PATHS
    assert document["paths"]["/health"]["get"]["security"] == []
    assert document["paths"]["/algorithms/{algorithm_key}/jobs"]["post"]["security"]
    assert document["paths"]["/artifacts/{artifact_id}"]["get"]["responses"]["200"]["content"]["application/octet-stream"]


def test_platform_openapi_exposes_cloud_assets_and_full_provenance():
    document = build_platform_openapi(app)
    schemas = document["components"]["schemas"]
    assert {"object_ref", "sha256", "size_bytes", "content_type", "crs", "bounds", "bands"} <= set(
        schemas["Asset"]["properties"]
    )
    required = set(schemas["Provenance"]["required"])
    assert {"git_commit", "algorithm_manifest_fingerprint", "parameter_hash", "output_provenance"} <= required
    assert schemas["Artifact"]["properties"]["reference"]["pattern"] == "^/artifacts/"
