import json
from pathlib import Path

p = Path(__file__).resolve().parents[1] / "output" / "_tmp_last_plan.json"

with p.open("r", encoding="utf-8-sig") as f:
    plan = json.load(f)

print("top-level:", list(plan.keys()))
print("summary keys (first 60):", list(plan.get("summary", {}).keys())[:60])
print("tables keys:", list(plan.get("tables", {}).keys()))
print("recommendations keys:", list(plan.get("recommendations", {}).keys()))
print("computed_core keys:", list(plan.get("computed_core", {}).keys()))

# Relevant deep keys
wm = plan.get("computed_core", {}).get("water_management", {})
print("computed_core.water_management keys:", list(wm.keys()))
print("computed_core.water_management.growth_stage_water keys:", list((wm.get("growth_stage_water") or {}).keys()))

fp = plan.get("recommendations", {}).get("fertilizer_plan", {})
print("recommendations.fertilizer_plan keys:", list(fp.keys()))
print("fertilizer_plan.总量:", fp.get("总量"))
print("fertilizer_plan.阶段拆分 keys:", list((fp.get("阶段拆分") or {}).keys()))
print("fertilizer_plan.N_P_K_总量比:", fp.get("N_P_K_总量比") or fp.get("N_P_K_比"))

stages = plan.get("summary", {}).get("阶段汇总") or plan.get("tables", {}).get("生育进程")
print("growth stage summary type:", type(stages).__name__)

