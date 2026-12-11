from generate_full_plan import build_full_plan

payload = {
    "targetYield": 900,
    "plantingVariety": "南粳46",
    "actualSowingDate": "2025-05-15",
    "actualTransplantDate": "2025-06-15",
}

p = build_full_plan(payload)
print("type=", type(p))
print("is_none=", p is None)
if isinstance(p, dict):
    print("keys=", list(p.keys()))
    print("summary_keys=", list((p.get("summary") or {}).keys())[:10])

