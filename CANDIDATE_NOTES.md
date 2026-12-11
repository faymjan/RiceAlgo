# rice-algorithms 发布候选说明（2026-12-04）

- 来源：本地已知远端跟踪基线 `origin/main`，完整提交 `0ca58bb518198ab8e6320a479746787ffed51008`（通过本地 Git 对象 `git archive` 提取，未使用 A/B 任一 dirty 工作树）。
- A/B 对照：本地 A=`fc6699b4851c`（dirty 40），本地 B=`26cb4444e730`（clean）；两者共同祖先 `e1276f97b17...`，互不为祖先；两者本地 `origin/main` 均为 `0ca58bb`。不按日期或 dirty 数量选择权威版本。
- 候选指纹（2026-12-04 复核，方法：对每文件相对路径+内容流式 SHA-256 再汇总）：tree_sha256=`8f64b87bf5286d5fa26c8b321c1dec1670f10f585d7ced1fdd0f35519426a521`；README_sha256=`eb899926a2af867d72794cf142dc2ddcb3ee2e8b1426fa678a5b210b8dc8678d`。
- 候选文件数：631（不含本说明文件；R3 README 原样保留，不改写文案）。

## 实际整改
- 候选基于干净 `origin/main`，未包含 A/B 的本地 dirty 改动、管理分区研究候选或未发布隔离分支。
- 排除 `.env` 非示例文件与 `*.tif/*.tiff/*.pdf/*.xlsx/*.db/*.sqlite`；保留合成 JSON golden cases 与示例模板。
- `.gitignore` 增加同类资产忽略规则。

## 有界验证
- `python -m compileall -q algorithm_hub algorithm_runtime cultivation_algorithm rgb_fertilizer satellite_fertilizer uav_multispectral_fertilizer rice_phenology_algorithm`：PASS（退出码 0）。
- `fixtures/algorithm_golden_cases` 下 27 个 JSON 全部可解析：PASS（27/27）。
- AST 本地模块引用解析：277 条算法包内部 import，未解析 0；`.tif` 引用均为测试中的合成路径字符串，非真实资产依赖。
- 未执行：五个算法服务的真实启动、GPU/遥感数据联调、pytest 全量、生产有效性验证。本机无 pytest/fastapi/sqlalchemy，无 wheel/vendor，运行时 smoke test NOT_RUN。研究验证与生产有效性必须分开表述。

## 剩余阻断
1. 远端实时默认分支与 commit 仍需认证复核；本候选只代表本地已知 `origin/main=0ca58bb`。
2. 允许披露的算法实现、第三方代码、科研结果与专利相关技术的授权范围仍需用户确认。
3. 管理分区等本地/隔离候选不得自动推送或描述为已获农艺验证。
4. 未通过完整启动/回归。

## 发布前必需
认证核对远端默认分支 → 用户确认授权范围 → 隔离环境启动验证 → 明确批准真实提交与公开。
