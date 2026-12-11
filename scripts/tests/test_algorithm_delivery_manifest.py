from scripts.validate_algorithm_delivery import validate_delivery_manifest


def test_five_algorithm_delivery_manifest_is_complete_and_traceable():
    assert validate_delivery_manifest() == []
