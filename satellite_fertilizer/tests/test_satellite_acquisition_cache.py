from __future__ import annotations

import concurrent.futures
import json
import sys
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

SATELLITE_ROOT = Path(__file__).resolve().parents[1]
if str(SATELLITE_ROOT) not in sys.path:
    sys.path.insert(0, str(SATELLITE_ROOT))

from satellite_acquisition import Element84EarthSearchProvider


def _raster(path: Path) -> None:
    with rasterio.open(
        path, "w", driver="GTiff", width=4, height=4, count=1, dtype="uint16",
        crs="EPSG:32651", transform=from_origin(500000, 3500000, 10, 10), nodata=0,
    ) as dst:
        dst.write(np.full((1, 4, 4), 1000, dtype=np.uint16))


def _materialize(provider: Element84EarthSearchProvider, source: Path) -> dict:
    return provider.materialize_asset(
        scene_id="S2-test", asset_id="red", href=str(source),
        acquired_at="2026-01-01T00:00:00Z", metadata={"raster:bands": [{"scale": 0.0001, "offset": 0.0}]},
    )


def test_cache_hit_preserves_identity_and_raster_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("SATELLITE_CACHE_ROOT", str(tmp_path / "cache"))
    source = tmp_path / "source.tif"
    _raster(source)
    provider = Element84EarthSearchProvider()

    first = _materialize(provider, source)
    second = _materialize(provider, source)

    assert first["source_mode"] == "ONLINE"
    assert second["source_mode"] == "CACHE"
    assert second["checksum_sha256"] == first["checksum_sha256"]
    assert second["raster"]["crs"] == "EPSG:32651"
    assert second["raster"]["scales"] == [1.0]
    manifest = json.loads((Path(second["local_path"]).parent / "manifest.json").read_text(encoding="utf-8"))
    assert {"provider", "scene_id", "asset_id", "acquired_at", "checksum_sha256", "cached_at", "raster"}.issubset(manifest)


def test_corrupt_cache_is_not_a_hit_and_is_atomically_rebuilt(tmp_path, monkeypatch):
    monkeypatch.setenv("SATELLITE_CACHE_ROOT", str(tmp_path / "cache"))
    source = tmp_path / "source.tif"
    _raster(source)
    provider = Element84EarthSearchProvider()
    first = _materialize(provider, source)
    Path(first["local_path"]).write_bytes(b"partial download")

    rebuilt = _materialize(provider, source)

    assert rebuilt["source_mode"] == "ONLINE"
    with rasterio.open(rebuilt["local_path"]) as dataset:
        assert dataset.width == 4
    assert not list((tmp_path / "cache").glob("*.staging-*"))


def test_provider_down_after_cache_warmup_still_returns_cached_raster(tmp_path, monkeypatch):
    monkeypatch.setenv("SATELLITE_CACHE_ROOT", str(tmp_path / "cache"))
    source = tmp_path / "source.tif"
    _raster(source)
    provider = Element84EarthSearchProvider()
    _materialize(provider, source)
    source.unlink()  # Simulates a provider becoming unavailable after a valid fetch.

    cached = _materialize(provider, source)

    assert cached["source_mode"] == "CACHE"
    with rasterio.open(cached["local_path"]) as dataset:
        assert dataset.width == 4


def test_same_scene_concurrent_requests_share_one_valid_cache_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("SATELLITE_CACHE_ROOT", str(tmp_path / "cache"))
    source = tmp_path / "source.tif"
    _raster(source)

    def run(_: int) -> dict:
        return _materialize(Element84EarthSearchProvider(), source)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(run, range(6)))

    assert sum(item["source_mode"] == "ONLINE" for item in results) == 1
    assert len({item["local_path"] for item in results}) == 1
    with rasterio.open(results[0]["local_path"]) as dataset:
        assert dataset.count == 1
