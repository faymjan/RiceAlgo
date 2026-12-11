import json
from pathlib import Path

from generate_full_plan import build_full_plan
from plan_normalization import normalize_for_pdf

# 读取你已有的模拟请求（你上传的 request_demo.json）
raw = json.loads(Path("data//request_demo.json").read_text(encoding="utf-8"))
raw["total_irrigation_mm"] = 120.5

raw["latitude"] = 31.2
raw["longitude"] = 121.5
raw["location"] = "31.2,121.5"

plan = build_full_plan(raw)
normalize_for_pdf(plan)

print("【调试】total_irrigation_mm =",
      plan["tables"]["水分管理"]["growth_stage_water"]["total_irrigation_mm"])

print("【调试】summary 灌溉需水_mm =",
      plan.get("summary", {}).get("灌溉需水_mm"))

print("【调试】tables 水分 灌溉需水_mm =",
      plan.get("tables", {}).get("水分", {}).get("灌溉需水_mm"))

print("【调试】computed_core.total_irrigation_mm =",
      plan.get("computed_core", {}).get("water_management", {}).get("growth_stage_water", {}).get("total_irrigation_mm"))

print("【调试】tables.水分管理.total_irrigation_mm =",
      plan.get("tables", {}).get("水分管理", {}).get("growth_stage_water", {}).get("total_irrigation_mm"))

print("【调试】options =",
      plan.get("original_input", {}).get("options"))

print("【调试】weather keys =",
      list((plan.get("weather") or {}).keys()))

print("【调试】nutrient_utilization_rates =",
      plan.get("original_input", {}).get("nutrient_utilization_rates"))
