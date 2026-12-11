# cultivation 黄金样例

正式业务键 `rice_cultivation_plan`，原生入口 `POST /api/full-plan/pdf/save`。`valid_request.json` 已于 2026-08-05 真实执行；参考输出目录 `cultivation_algorithm/resources/output/20260805_141015_722b21/`。它使用 `strict_weather=false`，气象兜底是确定性的，不代表外部天气可用性。成功后轮询 `/api/progress/{task_id}` 并下载 JSON/PDF。缺参和失败样例均不得进入重试循环。数据为联调参数，无个人数据。
