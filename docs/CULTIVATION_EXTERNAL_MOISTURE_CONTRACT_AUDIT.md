# Cultivation External Moisture Contract Audit

Scope is audit and decision only. No Cultivation scientific input, formula, rule or default is changed in this Platform work.

## Current facts

| Question | Finding |
|---|---|
| `CULTIVATION_MOISTURE_FIELD` | `moisture_g_per_kg` in `external_data.validate_soil`; a separate legacy/default display field is named `soil_moisture_g_per_kg` |
| `CULTIVATION_MOISTURE_UNIT` | g/kg, semantically gravimetric/measured-style soil input; not m³/m³ |
| `CULTIVATION_MOISTURE_REQUIRED` | NO; validation supplies a default when absent |
| `CULTIVATION_MOISTURE_USED_IN_FORMULA` | NO; repository reference audit found no computation read of either moisture field |
| `CULTIVATION_MOISTURE_USED_IN_RULE` | NO |
| `CULTIVATION_MOISTURE_ONLY_VALIDATION_FIELD` | YES |
| `CULTIVATION_CURRENT_ACCEPTED_SOURCE_TYPES` | no moisture-specific enum; caller/validated/default soil payloads can carry the field, and the generic `source` label is not a scientific source classifier |
| `AUTHORITATIVE_BULK_DENSITY_AVAILABLE` | NO |
| `VOLUMETRIC_TO_GRAVIMETRIC_SAFE_CONVERSION` | NO |

Open-Meteo/ECMWF IFS variables `soil_moisture_0_to_7cm` and `soil_moisture_7_to_28cm` are MODELLED/ESTIMATED volumetric water content in m³/m³. They cannot be written into the current measured-style g/kg field. Without authoritative field-specific dry bulk density, a defensible volumetric-to-gravimetric conversion is unavailable. Default, regional-average, neighboring-field or guessed bulk density is prohibited.

## Decision

`CULTIVATION_EXTERNAL_MOISTURE_DECISION=C_EXTERNAL_MOISTURE_INFORMATION_ONLY`

Modelled volumetric moisture may later be displayed as separately labelled environmental context with provider/model/depth/unit/valid time/retrieved time/provenance, but it must not enter the current Cultivation execution contract. If a future scientific review decides to use it, that work requires an independent contract-extension PR, fixtures, formula/rule impact analysis and source/unit migration. Platform productionization is not authorization for that change.

```text
MOISTURE_AUDIT_ONLY=YES
MOISTURE_ALGORITHM_CHANGE_IN_PLATFORM_PR=NO
MODELLED_MOISTURE_MARKED_AS_MEASURED_COUNT=0
NO_SILENT_UNIT_COERCION_GATE=PASS
```
