# Unified Tool Contract V1 下游迁移说明

适用下游：`rice_agent_system`、`smart-rice`

上游：`rice-algorithms`
契约版本：`tool_contract_version=1`

## 1. 上线原则

V1 是 additive contract。旧 route、旧请求和旧结果字段继续有效，下游可以分阶段迁移。迁移期间不得在下游复制科学公式、施肥单位换算、资源预算或新的 task/result/artifact 数据模型。

推荐读取入口：

- Registry：`GET /api/tool-contract/v1/tools`
- Manifest：`GET /api/tool-contract/v1/tools/{tool_id}/manifest`
- 请求预校验：`POST /api/tool-contract/v1/tools/{tool_id}/normalize-request`
- 已有 Hub 结果：优先读取 `canonical_result`，旧字段作为过渡 fallback

canonical tool ID：

| 业务工具 | canonical `tool_id` | 允许的旧 key |
|---|---|---|
| 栽培 | `cultivation` | `cultivation_algorithm`、`rice_cultivation_plan` |
| 生育期 | `phenology` | `rice-phenology`、`rice_phenology_prediction` |
| RGB | `rgb_fertilization` | `rgb`、`rgb_fertilizer` |
| 多光谱 | `multispectral_fertilization` | `m3m`、`uav` |
| 卫星 | `satellite_fertilization` | `satellite` |

## 2. Rice Agent 现状与迁移

审计基线：`2f5ed1efdcf0630b8fd60195176467429e1ebad5`。审计时工作树存在用户已有的未跟踪审计目录，本轮未修改。

最终收口状态：

- 复用既有 `app/adapters/algorithm_adapters.py`，在同一 adapter 增加 V1 common parser；未建立第二套 SDK、task store 或 result store。
- 优先消费 canonical manifest/status/result/artifact/error/warning/provenance，旧字段继续作为 provider fallback。
- 五工具通过同一 adapter cancel 语义调用 manifest 声明 route；现有业务任务生命周期记录取消，不把“停止轮询”伪装为完成。
- Phenology 优先使用 V1 async task route，旧 provider 才回退同步 `/api/predict`，且不伪造 confidence。
- 结果入库沿用现有 ingestion，只补充 tool contract/version/commit/provenance/scientific context 元数据；INVALIDATED 结果不复用。

已完成迁移原则：

1. Registry 启动时读取五个 V1 manifest；旧 `algorithm_key` 只保留为本地 alias，不再作为跨系统身份。
2. 在现有 `BaseAlgorithmAdapter` 内增加 common parser，优先消费 `canonical_result/status/artifacts/error`，没有 canonical 字段时才走旧解析。
3. 将 `_map_cultivation_status/_map_standard_status` 和各空间 adapter 的重复状态映射替换为 V1 六态映射。
4. 继续保留现有科学 safety、runtime commit 校验和 result registry；不要创建第二套 task/result store。
5. `TEMP_STORAGE_INSUFFICIENT/MEMORY_LIMIT/RESOURCE_LIMIT` 按 canonical error 分类，不进行普通自动重试；仅资源配置/容量改变后由用户或调度器重新提交。
6. Phenology 仍可同步执行，但在 Agent registry 内用 synthetic task/result envelope 表达；不得伪造 confidence。
7. 增加 contract fixture 测试：五 manifest、六状态、canonical result/artifact/error、legacy fallback、INVALIDATED 结果不复用。

## 3. Smart Rice 现状与迁移

审计基线：`d5a71a38302a64612e9c2c37394bfed1dc2395e9`，分支 `main`，审计时工作树清洁。本轮未修改。

最终收口状态：

- 复用 `rice-algorithms-server/src/service/canonical_algorithm_client.py` 作为唯一 thin adapter，Phenology 已纳入五工具 contract 表。
- source commit/clean worktree 继续 fail-closed；字段语义改由 V1 manifest 的 identity/resource/scientific governance/execution 描述。
- polling 统一识别 canonical 六态；common result/artifact/error 只维护一套 parser，legacy provider 仍可回退。
- 取消或本地等待中断会向 canonical algorithm service 转发 cancel；不能只停止轮询。
- GeoServer 发布优先使用 V1 artifact contract，且只接受 `VALID + PRESCRIPTION_GEOTIFF + PRIMARY_RESULT`；INVALIDATED/PARTIAL/QUARANTINED 不可发布。

最小迁移：

1. 保留 source commit fail-closed，但从 V1 manifest 读取 `tool_id/tool_contract_version/execution/resource/scientific_governance`；固定指纹只用于发布锁定，不再承载字段语义。
2. `CANONICAL_CONTRACTS` 缩减为部署地址与允许 commit，route/status/result/artifact 定义来自 Hub V1 registry。
3. polling 直接解析 canonical 六态；页面只读取 summary/common metrics/artifacts/error，专业字段继续由对应页面读取 `domain_result`。
4. artifact 下载按 `reference/role/validity`，仅接受 `VALID`；停止依赖服务端绝对 `output_dir` 和猜测文件名。
5. 把 Phenology 纳入 registry 时仍保留其同步/黑盒/无 confidence 差异。
6. timeout 按 manifest 的 `timeout_class` 解析成部署配置，并保持 proxy/Java/Python 链路上游 timeout 大于算法任务 timeout。
7. Smart Rice 不设置第二套 `SMART_RASTER_*` 预算；它只显示 canonical resource error，资源门禁仍由算法服务负责。

## 4. 取消能力闭环

五工具 manifest 已声明真实 cancel route，公共语义如下：

- pending/queued/running 均接受取消，重复取消幂等；
- success/failed 终态后的取消不接受，也不回滚终态；
- RGB/M3M/Satellite 终止运行中 child process tree，并在栅格安全边界检查取消；
- Phenology V1 async route 终止 Java 子进程，legacy sync route 保留；
- staging/partial artifact 不 promote，任务 result 为空，下一任务可正常执行；
- Rice Agent 与 Smart Rice 都调用上游 cancel；仍不得把“停止轮询”显示为 `CANCELLED`。

## 5. 建议迁移顺序

1. 部署本次 additive V1 上游，旧客户端继续工作。
2. 下游 CI 拉取并固定 V1 schema/fixtures，增加 dual-read 测试。
3. Rice Agent 先切 manifest 和 common response parser。
4. Smart Rice 再切 registry/status/artifact parser，保留旧 fallback 一个发布周期。
5. 比对五工具代表请求的新旧结果语义一致后，删除下游硬编码 route/parser；不得删除上游 legacy API。
6. 运行真实进程取消、重复取消、终态竞态、下一任务恢复和 partial artifact 负测后再启用生产取消入口。

## 6. 下游验收门禁

- 五个 canonical `tool_id` 可发现且 alias 可解析。
- 旧请求继续成功；canonical request normalization 不改科学参数。
- 六态 status、common progress、result、artifact、error/warning 均只维护一套 parser。
- resource error 不发生 retry storm。
- INVALID/PARTIAL/QUARANTINED artifact 不作为有效结果展示。
- Phenology 不伪造 confidence；M3M 未验证诊断仍隔离；Satellite legacy guarded 保留。
- runtime commit/dirty-worktree 校验继续 fail-closed。
- UI 只在上游接受取消后显示“取消请求已接收”，最终以服务返回的 `CANCELLED` 为准。
