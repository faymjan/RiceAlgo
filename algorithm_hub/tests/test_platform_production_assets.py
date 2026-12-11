from scripts.scan_repository_secrets import scan
from scripts.validate_algorithm_platform import validate


def test_production_compose_and_images_are_governed():
    gates = validate()
    assert gates["PRODUCTION_COMPOSE_GATE"] == "PASS"
    assert gates["ALGORITHM_INTERNAL_SERVICE_PUBLIC_EXPOSURE_COUNT"] == "0"
    assert gates["BUILD_TIME_SOURCE_IDENTITY_GATE"] == "PASS"


def test_repository_contains_no_recognizable_credentials():
    assert scan() == []
