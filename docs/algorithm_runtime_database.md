# Algorithm Runtime PostgreSQL Database

算法运行库说明——如何配置、运行迁移、执行 smoke 测试，以及上线前需要解决的风险项。

---

## 1. 概述

`algorithm_runtime` 模块在五个算法服务（栽培方案、RGB施肥处方、无人机多光谱、卫星遥感、水稻生育期预测）完成任务后，将运行状态写入 PostgreSQL 的 `alg.*` schema。

**边界说明（必读）**：

- 算法侧写入的是 **运行日志**（job / result / artifact metadata），不是业务结果。
- `algorithm_result_id` 是算法运行库内部 ID，**不是** `rice_agent_system` 业务侧的 `result_id`。
- 算法完成后通过 `summary.json` + result bundle manifest 交给 `rice_agent_system` 的 P1-29C ingestion 接收。
- 算法结果 **不能** 直接写入施肥记录、农事记录或产量记录，必须经人工审核。

---

## 2. 环境变量

### `RICE_ALGORITHMS_DATABASE_URL`

算法运行库唯一需要的 DB 配置项。**未设置时所有写库操作自动 no-op，不影响算法正常运行。**

```bash
# 格式 (asyncpg 驱动，推荐用于生产/开发)
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://user:password@host:5432/rice_algorithms_runtime"

# 格式 (psycopg3 驱动，用于集成测试 / smoke 脚本)
RICE_ALGORITHMS_DATABASE_URL="postgresql+psycopg://user:password@host:5432/rice_algorithms_runtime"

# 本地开发 / 测试用默认值
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test"
```

> **安全提醒**：不要把生产 URL 写入代码或 .env 文件提交到 git。使用 secrets manager 或 Kubernetes secret 注入。

### 旧变量兼容（已废弃）

`ALGORITHM_RUNTIME_DATABASE_URL` 仍可用，但新部署请统一使用 `RICE_ALGORITHMS_DATABASE_URL`。

---

## 3. 数据库创建

```sql
-- 在 PostgreSQL 中创建数据库
CREATE DATABASE rice_algorithms_runtime;
-- 测试库
CREATE DATABASE rice_algorithms_runtime_test;
```

---

## 4. 运行迁移

迁移文件位于 `migrations/001_alg_schema.sql`，包含：

- 创建 `alg` schema
- 11 张 `alg.*` 表（含 indexes、check constraints、JSONB 列）
- 5 条 `alg.algorithm_services` 种子数据

```bash
# 推荐：Python 脚本（无需 psql CLI，幂等，含验证输出）
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/init_algorithm_runtime_db.py

# 或直接使用 psql
psql "$RICE_ALGORITHMS_DATABASE_URL" -f migrations/001_alg_schema.sql
```

初始化完成后运行健康检查（只读，不写库）：

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/check_algorithm_runtime_db.py
```

完整部署流程（灰度升级、回滚方案、服务重启清单）见：
**[docs/deploy_algorithm_runtime_database.md](deploy_algorithm_runtime_database.md)**

迁移是幂等的：重复运行不会删除数据，不会 DROP 表。

---

## 5. 安装依赖

```bash
pip install -r algorithm_runtime/requirements.txt
```

关键依赖：

| 包 | 用途 |
|---|---|
| `sqlalchemy>=2.0` | ORM + 异步引擎 |
| `asyncpg>=0.29` | PostgreSQL 异步驱动（生产） |
| `psycopg[binary]>=3.1` | PostgreSQL 同步驱动（集成测试 / smoke 脚本） |
| `aiosqlite>=0.19` | SQLite 异步驱动（单元测试，无需 PostgreSQL） |

---

## 6. 运行 Smoke 测试

### 6a. 独立 smoke 脚本（不依赖 pytest）

```bash
# 使用默认本地测试 DB（postgres/123456@127.0.0.1:5432/rice_algorithms_runtime_test）
python scripts/smoke_postgres_runtime.py

# 指定自定义 DB URL
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://user:pass@host:5432/rice_alg_test" \
    python scripts/smoke_postgres_runtime.py
```

smoke 脚本验证项：
1. PostgreSQL 可连接
2. `create_alg_tables()` + schema 创建
3. 11 张 `alg.*` 表存在
4. 5 个算法的 `algorithm_services` 种子行存在
5. 必要 index 存在
6. `algorithm_artifacts` 无 binary/bytea 列
7. 五算法完整生命周期（create → start → progress → complete）
8. 失败路径（failed + error_message 落库）
9. `summary.json` 能生成且可 JSON 序列化
10. `RICE_ALGORITHMS_DATABASE_URL` 未设置时所有 bypass 调用 no-op

### 6b. 服务级 smoke 脚本（五算法真实任务路径）

```bash
# 验证五个算法服务的完整 bypass 写库路径（无需导入重型服务模块）
python scripts/smoke_four_algorithm_services.py

# 指定自定义 DB URL
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://user:pass@host:5432/rice_alg_test" \
    python scripts/smoke_four_algorithm_services.py
```

服务级 smoke 验证项（每个算法独立运行）：
1. **job 生命周期** — create → start → progress → complete（各算法进度阶段匹配真实代码）
2. **events 审计** — submitted / progress_updated / succeeded 事件均存在
3. **result 安全字段** — `numeric_result_allowed=False`, `review_required=True`, `blocked_actions` 非空
4. **artifact 元数据** — 仅记录 `storage_uri`（路径），`algorithm_artifacts` 表无 binary/bytea 列
5. **bundle manifest** — `algorithm_key` + `numeric_result_allowed=False` + artifacts 列表
6. **summary.json 字段** — 包含 P1-29C ingestion 所需全部字段
7. **失败路径** — 各算法 error_code 落库（cultivation: HTTP_EXCEPTION, rgb: TASK_FAILED, uav/sat: TASK_CRASHED）
8. **phenology 单次生命周期** — `bypass_log_phenology_prediction()` 写完整 job→result→bundle→succeeded，无 artifact
9. **no-op 验证** — `RICE_ALGORITHMS_DATABASE_URL` 未设置时 bypass_* 全部返回 None

### 6c. pytest 集成测试（需 PostgreSQL 可用）

```bash
cd algorithm_runtime

# 运行存储层集成测试（store-layer, alg_store_postgres.py）
python -m pytest tests/test_alg_store_postgres.py -v

# 运行服务级 bypass 集成测试（test_service_level_bypass.py）
# 覆盖五算法 bypass 调用模式、failure path、summary.json、no-op
python -m pytest tests/test_service_level_bypass.py -v

# 仅运行不需要 PostgreSQL 的 noop 单元测试
python -m pytest tests/test_alg_store_noop.py tests/test_bypass_noop.py -v

# 运行全部集成 + 单元测试
python -m pytest tests/ -v
```

集成测试会在 `asyncSetUp` 中自动调用 `create_alg_tables()` 和 seed，不需要提前手动跑迁移。

---

## 7. Result Bundle 交付链路与 P1-29C ingestion 契约

### 7.1 数据流

```
算法服务 (task 完成)
  → 调用 make_summary_json()
  → 写出 summary.json 到任务输出目录
  → alg.result_bundles 写入 manifest_json

rice_agent_system (P1-29C)
  → 读取 summary.json（不直接访问 alg.* 数据库）
  → POST /api/algorithm-results/ingest-summary
  → 经人工审核后决定是否写入业务记录
```

### 7.2 summary.json 字段契约

`make_summary_json()` 输出的完整字段集（即 P1-29C ingestion 接收方需要校验的字段）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `algorithm_key` | string | 注册算法标识（五个算法之一）|
| `algorithm_version` | string | 算法版本号 |
| `job_id` | UUID string | 算法侧运行 ID（≠ 业务 result_id）|
| `external_task_id` | string | 平台侧 task_id，仅作关联用 |
| `result_type` | string | cultivation_plan / prescription_map / satellite_prescription |
| `output_mode` | string\|null | 仅 satellite 有值（"quantitative"）|
| `scope` | dict | 可选 scope 元数据 |
| `summary` | dict | 算法特定结果摘要（无业务主数据）|
| `numeric_result_allowed` | bool | **永远为 false**，结果不可直接作为数值执行 |
| `review_required` | bool | **永远为 true**，必须经人工审核 |
| `confidence_level` | string | low / medium / high / unknown |
| `blocked_actions` | list[string] | 禁止自动执行的动作 |
| `limitations` | list[string] | 结果局限性说明 |
| `artifacts` | list[dict] | 输出文件元数据（见下节）|

### 7.3 artifact 字段边界

`make_summary_json()` 输出的 artifact 条目 **仅包含** 以下五个字段：

```
type                  — 文件类型标识
file_name             — 原始文件名
public_download_path  — 相对 API 路径（/api/download/...）
mime_type             — MIME 类型
is_primary            — 是否主要输出文件
```

**绝对不会出现**：`storage_uri`（内部路径）、`size_bytes`（内部元数据）、任何本地文件系统路径。

`storage_uri` 仅保存在 `alg.algorithm_artifacts` 表中，供算法侧审计追溯，**不暴露给 ingestion 层和前端**。

### 7.4 ingestion 安全门控

P1-29C ingestion 侧在接收 summary.json 时必须验证：

1. `numeric_result_allowed == false` — 否则拒绝，不得作为数值型执行处方
2. `review_required == true` — 否则拒绝，结果未经审核标记
3. `blocked_actions` 非空 — 校验不允许自动执行的动作
4. payload 不含 `user_id`/`org_id`/`farm_id`/`result_id`（业务主数据不应从算法侧带入）
5. artifact 条目不含 `storage_uri`（内部路径泄露检查）

### 7.5 运行契约验证工具

```bash
# 快速 fixture 验证（无 DB，无依赖）
python scripts/validate_summary_payloads.py

# 完整 contract smoke（无 DB）
python scripts/smoke_result_bundle_contract.py

# 可选：携带 rice_agent_system 本地服务，发送到真实 ingest 端点（Step 6）
RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \
    python scripts/smoke_result_bundle_contract.py

# pytest contract 测试（无 DB，36 个测试，0.05s）
python -m pytest algorithm_runtime/tests/test_summary_payload_contract.py -v
```

### 7.5a 真实跨仓 ingest-summary HTTP smoke（C4）

离线契约验证通过后，可进一步向 `rice_agent_system` 的真实端点做 HTTP 联调，验证完整的跨仓交付链路。

#### 运行方式

```bash
# 仅设置 RICE_AGENT_SYSTEM_BASE_URL — 所有 HTTP 检查自动 SKIP，脚本以 0 退出
python scripts/smoke_ingest_summary_http.py

# 真实联调（带 Bearer token）
RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \
RICE_AGENT_SYSTEM_INTERNAL_TOKEN=dev-internal-token \
    python scripts/smoke_ingest_summary_http.py

# 或使用原始 Header
RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \
RICE_AGENT_SYSTEM_AUTH_HEADER="X-Internal-Token: dev-token" \
    python scripts/smoke_ingest_summary_http.py
```

#### pytest 网络测试（默认 skip）

```bash
# 离线 — 全部 skip，不失败
pytest algorithm_runtime/tests/test_ingest_summary_http_contract.py -v

# 联调
RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \
RICE_AGENT_SYSTEM_INTERNAL_TOKEN=dev-token \
    pytest algorithm_runtime/tests/test_ingest_summary_http_contract.py -v
```

#### HTTP smoke 验证项

| # | 验证内容 |
| --- | ------- |
| 1 | 四个成功 payload 被 rice_agent_system 接收（2xx） |
| 2 | 伪装成功的 failed-job payload 被拒绝（4xx） |
| 3 | 响应包含业务侧 `result_id`，且不等于算法侧 `job_id` |
| 4 | 响应中 `blocked_actions` / `limitations` / 安全字段被保留 |
| 5 | 响应 body 不含 `storage_uri`、raw 本地路径、localhost URL |
| 6 | 响应 artifact `public_download_path` 为相对 API 路径，非 raw path |

#### 认证环境变量

| 变量 | 说明 |
| --- | --- |
| `RICE_AGENT_SYSTEM_INTERNAL_TOKEN` | Bearer token，作为 `Authorization: Bearer <token>` 发送（优先） |
| `RICE_AGENT_SYSTEM_AUTH_HEADER` | 原始 `Header: value` 字符串，如 `X-Internal-Token: secret` |

### 7.6 失败任务边界

- `bypass_fail_job()` 调用后，服务代码 **不再调用** `make_summary_json()`
- 失败任务不产生 summary.json 文件
- 契约验证器会拒绝任何包含 `numeric_result_allowed=true` 或 `review_required=false` 的 payload
- `alg.algorithm_jobs.status = 'failed'` 的记录 **不会** 产生 `alg.algorithm_results` 行

---

## 8. alg.* schema 表结构速览

```
alg.algorithm_services          — 算法服务注册表（FK 根节点）
alg.algorithm_jobs              — 每次任务调用一行
alg.algorithm_results           — 成功任务的结果记录（含安全元数据）
alg.algorithm_artifacts         — 输出文件元数据（路径/大小，不含文件内容）
alg.algorithm_events            — 追加式事件日志
alg.result_bundles              — 结果包 manifest（对应 summary.json）
alg.webhook_deliveries          — 出站 webhook 投递日志（预留）
alg.cultivation_plan_summaries  — 栽培方案特定汇总
alg.rgb_prescription_summaries  — RGB处方特定汇总
alg.multispectral_prescription_summaries — 多光谱处方特定汇总
alg.satellite_prescription_summaries    — 卫星处方特定汇总
```

大文件（GeoTIFF、PDF、ZIP）**不进 DB**，仅在 `algorithm_artifacts.storage_uri` 记录路径。

---

## 8. 上线前未覆盖的风险项

以下风险在当前 smoke 测试中**未被验证**，上线前必须逐项解决。

### 8.1 大文件存储（高优先级）

- 当前：`storage_uri` 仅记录本地路径（`/data/tasks/xxx/result.tif`）
- 风险：容器重启或多实例部署时文件丢失
- **行动项**：接入对象存储（MinIO / S3），`storage_uri` 改为 `s3://bucket/key` 格式；`algorithm_runtime` 代码本身无需改动（只存路径）

### 8.2 生产数据库凭据管理

- 当前：smoke 脚本和测试硬编码了 `postgres/123456`
- 风险：凭据泄露、权限过大
- **行动项**：
  - 为算法运行库单独创建低权限账号（仅 `INSERT/SELECT/UPDATE` 权限于 `alg.*`）
  - 通过 secrets manager（Vault / K8s secret）注入 `RICE_ALGORITHMS_DATABASE_URL`
  - 禁止 `DROP TABLE`、`TRUNCATE` 权限

### 8.3 生产备份与恢复

- 当前：无备份策略
- **行动项**：配置 pg_dump 定期备份；测试从备份恢复的流程

### 8.4 连接池配置

- 当前：`pool_size=5, max_overflow=10`（适合单实例）
- 风险：多实例部署（K8s Deployment replicas > 1）时连接数超限
- **行动项**：引入 PgBouncer 或调整 pool 参数；或使用 `NullPool` + 外部连接池

### 8.5 `alg.algorithm_jobs.status` CHECK 约束

- 当前 ORM 模型无 CHECK 约束，SQL migration 有
- 如果通过 ORM `create_all`（非 SQL 文件）创建表，CHECK 约束会丢失
- **行动项**：生产环境始终通过 `psql migrations/001_alg_schema.sql` 运行迁移，不依赖 ORM `create_all`

### 8.6 时区一致性

- 所有时间戳列为 `TIMESTAMPTZ`（含时区）
- `_utcnow()` 使用 `datetime.now(timezone.utc)`，正确
- **行动项**：确保 PostgreSQL 服务器和应用服务器时区均为 UTC

### 8.7 `summary.json` 与 `rice_agent_system` 对接

- ✅ 四个异步算法服务均已在任务完成后写出 `summary.json`：
  - `cultivation_algorithm/main.py:1266`
  - `rgb_fertilizer/web_app.py:420`
  - `satellite_fertilizer/tasks.py:311`
  - `uav_multispectral_fertilizer/tasks.py:259`
- phenology 为同步服务，无输出文件，无需 `summary.json`
- 写入模式（各服务统一）：
  ```python
  summary = make_summary_json(algorithm_key=..., alg_job_id=..., ...)
  (output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
  ```
- **行动项**：`rice_agent_system` P1-29C ingest-summary 接口上线后，运行 `smoke_ingest_summary_http.py` 验证端到端对接（C4 smoke，需 `RICE_AGENT_SYSTEM_BASE_URL`）

### 8.8 `alg.webhook_deliveries` 重试机制

- 当前表已存在，但无发送逻辑（预留）
- **行动项**：上线前如需 webhook 通知，需实现投递 worker

---

## 9. 数据流边界（防止业务污染）

```
rice_agent_system (P1-29C)
    ↓  调用算法 API，传入 caller_task_id
algorithm service (cultivation / rgb / uav / satellite)
    ↓  写入 alg.algorithm_jobs (caller_task_id = 平台侧 task id，仅作关联用)
    ↓  完成后写出 summary.json + artifacts
    ↓  通过 result bundle manifest 告知下游
rice_agent_system ingestion (P1-29C)
    ↓  读取 summary.json，按自身逻辑决定是否 ingestion
    ↓  经人工审核后才可写入施肥记录/农事记录
```

**算法侧不持有、不写入 `rice_agent_system` 的任何业务主数据（user_id / org_id / farm_id）。**  
这些字段在 `sanitize_runtime_json()` 中被主动过滤，不落入 `alg.*` 表。
