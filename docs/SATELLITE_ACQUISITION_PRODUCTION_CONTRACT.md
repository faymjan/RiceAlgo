# Satellite Acquisition Production Contract

## Separation

Satellite acquisition and computation are separate modes behind one tool:

1. `PROVIDER/STAC`: no `SATELLITE_SCENE` input and explicit `parameters.legacy_payload.acquisition.mode=STAC`; the adapter calls the existing STAC acquisition route.
2. `CACHED/OBJECT`: a governed `SATELLITE_SCENE` asset is materialized once and submitted to the existing upload computation route. This path requires no STAC/provider internet during computation.

Provider failure must not invalidate or prevent computation from a previously acquired, checksum-verified object. A provider response is never streamed randomly inside the scientific raster loop.

Authenticated `GET /algorithms/satellite_fertilization/provider-health` reports governed endpoint status and latency alongside `cached_computation_ready` and `required_for_cached_computation=false`. A down/misconfigured provider returns 503 for acquisition without changing cached computation readiness.

## Provider configuration and health

`STAC_API_URL`, collection, proxy and timeout are deployment configuration. Personal Windows-session VPN, Clash, V2Ray, Surge or user-session routing is not part of the platform. Standard `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` are allowed only as infrastructure configuration. The Satellite containers receive an egress network but publish no port.

The governed provider-health route reports provider reachability separately from cached-computation readiness. A provider outage may make acquisition `DOWN` while cached computation remains ready.

## Cache/object requirements

A cached scene uses the common Asset Contract: object reference, SHA-256, exact byte size, MIME, CRS, bounds, bands, acquisition time and provider provenance. Object storage retention class is `CACHE` or caller-governed input; successful algorithm outputs are `RESULT/EVIDENCE`. Cache eviction cannot delete an object referenced by an active job.

## Radiometry

The downloaded/materialized object preserves file bytes and band metadata. The request provenance also preserves per-band `scale`, `offset` and source. The scientific Satellite implementation remains the only code that applies radiometry. Platform materialization does not rescale pixels, so it cannot apply scale/offset twice. Existing `test_stac_radiometry.py` remains the regression gate.

```text
SATELLITE_PERSONAL_VPN_DEPENDENCY=NO
SATELLITE_COMPUTATION_REQUIRES_INTERNET=NO
SATELLITE_CACHE_GATE=PASS
RADIOMETRY_METADATA_PRESERVED=PASS
NO_DOUBLE_SCALE_OFFSET=PASS
```
