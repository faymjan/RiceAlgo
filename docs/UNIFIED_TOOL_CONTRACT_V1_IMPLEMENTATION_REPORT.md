# Unified Tool Contract V1 实施报告

日期：2026-08-28

仓库：`E:\A-PL\rice-algorithms`

起始提交：`a0d7e5e214e8f789c2a6fb3fd5accb7945e5a6d4`
分支：`codex/bounded-memory-raster-runtime-20260826`

## 1. 结论

V1 additive common layer 已落地：五工具 identity/manifest、request normalizer、确定性 idempotency、六态 status、result/artifact/error/warning、health/version、resource/scientific governance、Hub registry、Python SDK、Schema、fixtures 和 contract tests 已形成一套实现。

本轮没有修改科学公式、专业参数含义、算法结果、bounded-memory 或科学 provenance；旧 API 和旧响应字段继续工作。

完整项目门禁暂不能标记 PASS，原因不是测试失败，而是三个真实边界尚未闭环：

1. 五个 legacy service 没有可证明的 cooperative cancel route；SDK fail-closed 返回 unsupported，不伪造 `CANCELLED`。
2. Rice Agent / Smart Rice 本轮按目标仓范围只做只读审计和 handoff，尚未切换到 V1 parser。
3. Phenology 当前没有独立产品 UI，只有 FastAPI `/docs`，因此不能宣称五个产品页面的信息架构都已统一。

当前工程状态应标记为 `PARTIAL`，而不是虚假的 `PASS`。

## 2. 原不一致与已统一项

原来不一致包括：工具 ID/alias、同步与异步调用形态、status 值、progress 字段、result 位置、artifact 文件表示、error/detail 格式、health/version 深度、单位表达和科学治理声明。

现在统一：

- canonical tool ID 与 alias mapping；
- manifest 的 identity、capabilities、input assets、parameter schema、execution、resource、scientific governance；
- request 顶层 `context/inputs/parameters/execution/client_metadata`；
- 六态 task status 和公共 stage；
- result 的 common summary/metrics/artifacts/provenance/warnings/scientific_context/domain_result；
- artifact 的 type/role/reference/checksum/validity；
- error category、warning、resource retry 语义；
- health/version 中的 tool contract 和 algorithm commit；
- 空间页面共用施肥控制文案、Ns 纯氮单位和共享 result card。

## 3. 明确保留的差异

- Cultivation 的栽培规则字段、建议结构和 PDF/JSON 报告。
- Phenology 的外部 Java 黑盒、11 参数顺序、同步调用以及“不提供 confidence”。
- RGB 的 RGB 指数和已验证处方链。
- M3M 的多波段/NDRE/NDVI，以及 PNC/Nc/NNI 未验证诊断隔离。
- Satellite 的 STAC/AOI/云量、sync/async 混合入口和 legacy guarded。
- 各算法的专业字段仍在 `parameters/domain_result`，没有制造同义假字段。

## 4. Request、result、status、artifact、error、unit

Canonical request 示例和完整字段见 `UNIFIED_TOOL_CONTRACT_V1.md`。Legacy 请求通过 normalizer 进入 common envelope，再由一个 adapter 映射回原 route。自动生成的 asset ID 和 idempotency fingerprint 都是内容确定性的；fingerprint 使用 tool version、context、输入 identity/checksum 和 parameter hash，不受 request ID、priority 或 caller metadata 影响。

Canonical result 只允许 `SUCCEEDED` 任务生成 valid envelope。公共信息位于 summary/metrics/artifacts/provenance，专业结果位于 `domain_result`。Provenance 始终带 tool version、algorithm commit、parameter snapshot、input checksum 键、evidence ID 列表和 generated time；未知值明确为 null/空集合，不伪造来源。

Status 统一为 `PENDING/QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED`。当前 cancel 只是契约能力声明，未有真实 route 的服务会返回 `UNSUPPORTED_INPUT`。

Artifact 统一为受控 reference 和 `VALID/INVALIDATED/PARTIAL/QUARANTINED`；服务器绝对本地路径会被拒绝。Error 统一 category，同时保留旧 code/detail；资源错误设置 `retry_after_resource_change=true` 且不是普通 retryable。

单位统一枚举；Ns 对外为 `KG_N_PER_HA`，商品肥为 `KG_PRODUCT_PER_HA/KG_PRODUCT_PER_MU`。kg/ha 与 kg/亩仍只走既有共享 helper，`1 ha = 15 mu`，没有复制换算公式。

## 5. Rice Agent 与 Smart Rice

Rice Agent 可以把现有五个 adapter 收敛成一个 common response parser，保留 registry、科学安全和 runtime identity；Smart Rice 可以把固定 route/status/file-name 表改成 manifest 驱动，并按 artifact reference/validity 消费结果。两者都不需要新的 temp budget 或 result store。

逐文件审计和迁移步骤见 `UNIFIED_TOOL_CONTRACT_V1_DOWNSTREAM_HANDOFF.md`。

## 6. UI 与视觉验证

- RGB、M3M、Satellite：1440×900 与 390×844 实际浏览器检查通过，无横向溢出；统一“算法自动 / 自定义范围 / 基准施肥量（商品肥）/ 商品肥单位 / 最终商品肥执行量”。
- RGB、M3M 的 Ns 明确显示“基准施氮量 Ns（纯氮 kg/ha）”；Satellite 明确显示“目标施氮量 Ns（纯氮 kg/ha）”。
- Cultivation：1440×900 通过；首次 390×844 检出固定 480px pane 导致横向溢出，已改为 mobile stack，复验通过。
- Phenology：`/docs` 在 1440×900 与 390×844 无横向溢出；但它不是独立产品 UI，不能计作五页面语义完全收口。

所有视觉 QA 临时服务均已关闭，18001/18256/18255/24255/19094 均已释放。

## 7. 验证结果

按各服务独立 pytest 进程运行，避免仓库内同名测试模块和各算法 `config.py` 的跨服务 import 污染：

- common runtime / Hub / Phenology / UI contract：143 passed，1 skipped；
- Cultivation：7 passed；
- RGB：8 passed；
- M3M：20 passed；
- Satellite：52 passed。

合计：`230 passed, 1 skipped`。另外完成 Python compile、JSON Schema 自校验、HTML 内嵌 JavaScript 语法检查和 `git diff --check`。

本轮未触碰 algorithm core，按任务约定无需重跑 927MB / 963MB 大图。

## 8. 第六个算法接入

新算法只需实现：tool manifest、request adapter、专属 parameter schema、task lifecycle/真实 cancel 声明、result/domain_result、artifact、error/warning、version/health、resource class、scientific governance 和五类 fixtures/contract tests。不得复制公共 helper、另建 task/result/artifact 体系或为统一修改科学公式。

完整 checklist 位于 `UNIFIED_TOOL_CONTRACT_V1.md#17-new_tool_onboarding_checklist`。

## 9. 剩余 blocker

- 上游：设计并验证真实 cooperative cancellation；停止 worker/child process、释放 reservation、清理 temp、更新 DB/task state 必须是一个闭环。
- Rice Agent：dual-read `canonical_result`，再去掉重复 route/status/result/artifact parser。
- Smart Rice：从 V1 registry 驱动工具发现/status/artifact/timeout，解除旧 commit fingerprint 对字段语义的承载。
- Phenology：如产品要求独立页面，基于 parameter schema/result envelope 实现薄 UI，并补 desktop/mobile 语义验收。
