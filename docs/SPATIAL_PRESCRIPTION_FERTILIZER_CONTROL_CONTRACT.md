# Spatial Prescription Fertilizer Control Contract

Status date: 2026-08-26

## Inventory before unification

| Tool | Existing baseline field | Existing control fields | Existing user unit controls |
|---|---|---|---|
| RGB | `Ns`: target pure nitrogen, not fertilizer-product baseline | `dose_control_mode`, `min_rate_kg_per_mu`, `max_rate_kg_per_mu`; UI checkbox and absolute range | fixed kg/亩 only |
| M3M | `Ns`: target pure nitrogen, not fertilizer-product baseline | `dose_control_mode`, canonical min/max plus deprecated kg/mu and jin/mu aliases; UI checkbox and absolute range | fixed kg/亩 only |
| Satellite | `Ns` plus real product baseline `R_product` selected by `baseline_mode` | `dose_control_mode`, `min_rate_kg_per_mu`, `max_rate_kg_per_mu`; UI checkbox and absolute range | `R_product` and range fixed to kg/亩 |

All three existing machine prescription contracts use fertilizer product `kg/mu`. `Ns` remains a separate agronomic input in pure nitrogen `kg N/ha`; it is not renamed or treated as product dose.

## Unified user model

Each page exposes one **施肥参数** panel:

- control strategy: existing `AUTO` or custom `USER_RANGE`;
- baseline fertilizer-product rate, required only for custom control (Satellite reuses `R_product`);
- display unit: `KG_PER_MU` (公斤/亩) or `KG_PER_HA` (公斤/公顷);
- input method: `ABSOLUTE_RANGE` or `RELATIVE_PERCENT`;
- a live summary in both units.

The two display units are exactly equivalent:

```text
kg/ha / 15 = kg/mu
kg/mu * 15 = kg/ha
```

Absolute input validates finite values, `base > 0`, `min >= 0`, `max > 0`, and `min <= max`. The established backend contract permits a baseline outside an absolute range, so that compatibility is retained.

Relative input uses non-negative down/up percentages, requires `down < 100`, and computes:

```text
min = base * (1 - down / 100)
max = base * (1 + up / 100)
```

For example, base `12 kg/亩`, down `20%`, up `25%` normalizes to `9.6–15 kg/亩`. The equivalent `180 kg/ha` input normalizes identically.

## Boundary and compatibility

The browser normalizer submits only the established fields:

```text
dose_control_mode=USER_RANGE
min_rate_kg_per_mu=<canonical fertilizer product kg/mu>
max_rate_kg_per_mu=<canonical fertilizer product kg/mu>
```

`RELATIVE_PERCENT`, display unit, and UI baseline are input conveniences and do not enter the scientific core. In `AUTO`, stale custom values are not submitted. Existing requests containing only canonical min/max continue unchanged; M3M deprecated aliases remain supported.

Machine rasters, DJI artifacts, result schema, fertilizer-product semantics, bounded-memory paths, Satellite legacy rank/tie behavior, and the 0.98 guard are unchanged.

The shared Python reference implementation is `algorithm_runtime/fertilizer_control.py`; cross-page tests require every independent HTML page to mirror its enum, validation, conversion, and canonical payload boundary.

## Verification

Browser interaction against the three live services verified:

- custom panel visibility and Chinese labels;
- `12/9/15 kg/亩` switching live to `180/135/225 kg/ha` without changing meaning;
- `20%` down and `25%` up producing `9.6–15.0 kg/亩` and `144–225 kg/ha`;
- AUTO hiding custom fields and restoring its existing hint;
- no browser console errors.

Repository regression results: algorithm runtime `170 passed, 20 skipped`; RGB `87 passed, 8 skipped`; M3M `171 passed, 1 skipped`; Satellite `285 passed`; cultivation `170 passed`; phenology `12 passed, 1 skipped`; root `3 passed`; scripts `21 passed`; five-algorithm delivery manifest PASS.
