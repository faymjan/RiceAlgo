# Consumer Compatibility Matrix

Read-only audit sources: Smart Rice `rice-algorithms-server/src/service/canonical_algorithm_client.py`, its production Compose, and Rice Agent `rice-agent-backend/app/adapters/algorithm_adapters.py` plus settings/client services. No downstream file was modified.

| Capability | Current Smart Rice | Current Rice Agent | Target Platform | Classification |
|---|---|---|---|---|
| Discovery | hard-pinned service manifest/version per service | Hub status plus per-tool registry/adapters | `GET /algorithms`, `/version` | `COMPATIBLE_ADAPTER` |
| Base URLs | four direct localhost/service URLs; service containers embedded in Smart Rice topology | five per-tool base URLs plus Hub | one Gateway base URL | `COMPATIBLE_ADAPTER` |
| Auth | direct service behavior | direct service behavior | consumer-specific key + consumer/request/trace headers | `COMPATIBLE_ADAPTER` |
| Submit | JSON/multipart direct routes | per-tool JSON/multipart adapters | V1 JSON job submit | `COMPATIBLE_ADAPTER` |
| Large input | local/multipart staging and local materialization | upload file maps | object/signed/controlled asset with SHA-256 | `COMPATIBLE_ADAPTER` |
| Status/cancel | direct progress and V1 cancel | direct progress/cancel | common job/batch routes, same six states | `UNCHANGED` semantics; adapter route change |
| Result | V1-aware result plus local output materialization | `AdapterResult`, Existing Result ingestion/persistence | V1 result, stable artifact refs, richer provenance | `COMPATIBLE_ADAPTER` |
| Scientific params/units | canonical service payloads | canonical V1 mapping | same V1 normalizer and legacy adapter | `UNCHANGED` |
| Consumer business state | farms/GIS/UI/result persistence | authority/context/task/result/evidence | stays downstream | `UNCHANGED` |

Legacy routes remain available during migration, so `BREAKING_CHANGE_COUNT=0`. Consumers do not need a simultaneous cutover. The target adapter change is material but additive: upload/register the asset, call one base URL, map Platform IDs, then use the existing business result ingestion.

Smart Rice currently contains a historical `rgb_lib` copy and embeds algorithm services in its production Compose. This Platform PR neither modifies nor deletes it. Smart Rice must disable/remove that copy and service ownership in its own governed migration only after Platform parity is accepted; copying more algorithm logic is prohibited.

Rice Agent already has five thin adapters and understands V1 canonical result/error/provenance. It should replace route-specific network calls, not its authority, orchestration or Existing Result behavior.
