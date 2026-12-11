# Algorithm Runtime Database — 部署指南

适用场景：将线上算法服务从**无数据库版本**升级到 **PostgreSQL runtime DB 版本**。

---

## 1. 两种运行模式

### No-op 模式（第一阶段保护模式）

`RICE_ALGORITHMS_DATABASE_URL` **未设置**时：

- `algorithm_runtime.db._db_available = False`
- 所有 `bypass_*` 函数直接返回 `None`，不访问任何数据库
- 算法核心逻辑（PDF 生成、处方图计算、卫星影像处理）**完全不受影响**
- 不需要任何代码改动，不会产生错误日志

**这是当前线上无数据库版本升级时的第一阶段保护模式。**
部署新版本代码但不设置 `RICE_ALGORITHMS_DATABASE_URL`，生产服务行为与升级前完全一致。

### DB-enabled 模式

`RICE_ALGORITHMS_DATABASE_URL` **已设置**时：

- 引擎在模块导入时初始化（`algorithm_runtime/db.py: _init_engine()`）
- 每次算法任务完成时，`bypass_complete_job()` 异步写入 `alg.*` 表
- 写入表包括：`alg.algorithm_jobs`、`alg.algorithm_events`、`alg.algorithm_results`、`alg.algorithm_artifacts`、`alg.result_bundles`
- 大文件（GeoTIFF / PDF / ZIP）**不进入 PostgreSQL**，仅写 artifact metadata（路径/大小）
- 写库失败被 `try/except` 捕获为 warning 日志，**不影响算法任务返回结果**
- `summary.json` / result bundle metadata 供 `rice_agent_system` ingest-summary 使用

---

## 2. 环境变量清单

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `RICE_ALGORITHMS_DATABASE_URL` | 启用 DB 时必填 | 算法运行库主 DB 连接串（见格式示例） |
| `ALGORITHM_RUNTIME_DATABASE_URL` | 已废弃 | 旧变量，兼容保留，新部署统一用上方变量 |
| `RICE_AGENT_SYSTEM_BASE_URL` | C4 HTTP smoke 用 | `rice_agent_system` ingest endpoint 基础地址 |
| `RICE_AGENT_SYSTEM_INTERNAL_TOKEN` | C4 HTTP smoke 用 | Bearer token，格式：`Authorization: Bearer <token>` |
| `RICE_AGENT_SYSTEM_AUTH_HEADER` | C4 HTTP smoke 备选 | 原始 Header 字符串，如 `X-Internal-Token: secret` |

> **artifact 存储**：无专用环境变量。`storage_uri` 由各算法服务自行传入 `bypass_complete_job()` 的 `artifacts` 列表，格式为本地路径（`/data/tasks/…`）或对象存储 URI（`s3://…`）。升级为对象存储时只需修改各服务写入的路径字符串，`algorithm_runtime` 代码无需改动。
>
> **现有算法服务 API key**：各算法服务（栽培方案、RGB、UAV、卫星）如有独立 API key，由对应服务自行管理，不由 `algorithm_runtime` 使用。

`RICE_ALGORITHMS_DATABASE_URL` 格式：

```bash
# 生产（asyncpg 驱动，推荐）
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime"

# 集成测试 / smoke 脚本
RICE_ALGORITHMS_DATABASE_URL="postgresql+psycopg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime"

# 本地开发默认值（smoke 脚本不设置时使用此值）
# postgresql+asyncpg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test
```

> **安全**：不要将连接串写入代码或提交到 git。使用 K8s Secret / Vault / 部署平台的 secret 注入。

---

## 3. 生产初始化

### 方式一：Python 脚本（推荐，无需 psql CLI）

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime" \
    python scripts/init_algorithm_runtime_db.py
```

`init_algorithm_runtime_db.py` 执行内容：

- 读取并执行 `migrations/001_alg_schema.sql`（完整 DDL，含 CHECK 约束和 GIN 索引）
- 验证 11 张表、seed rows、indexes、safety columns、无 binary 列
- 幂等：可重复执行，不删除数据，不 DROP 表
- 每步输出 PASS/FAIL，任一失败则 exit 1

### 方式二：psql 直接执行 SQL 文件

```bash
psql "$RICE_ALGORITHMS_DATABASE_URL" -f migrations/001_alg_schema.sql
```

`migrations/001_alg_schema.sql` 包含 `CREATE TABLE IF NOT EXISTS`、`CREATE INDEX IF NOT EXISTS`、`ON CONFLICT DO UPDATE` seed，可安全重复执行。

### 生产健康检查

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/check_algorithm_runtime_db.py
```

`check_algorithm_runtime_db.py` 是**只读**检查，验证：

1. PostgreSQL 可连接
2. `alg` schema 存在
3. 11 张必要表存在
4. algorithm_services 中 5 个算法服务 seed 行存在
5. 必要索引存在
6. safety columns 存在（`numeric_result_allowed`、`review_required`、`blocked_actions`、`limitations`）
7. alg.* 表中无 binary/bytea 列
8. safety columns 默认值正确（`numeric_result_allowed=false`，`review_required=true`）

### 3.1 创建数据库

```sql
-- 在 PostgreSQL 超级用户下执行
CREATE DATABASE rice_algorithms_runtime;
-- 测试用
CREATE DATABASE rice_algorithms_runtime_test;
```

### 3.2 创建专用账号（最小权限）

```sql
CREATE USER rice_alg WITH PASSWORD 'CHANGE_ME';

-- 仅授予 alg.* 下的读写权限，禁止 DDL
GRANT CONNECT ON DATABASE rice_algorithms_runtime TO rice_alg;
GRANT USAGE ON SCHEMA alg TO rice_alg;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA alg TO rice_alg;
ALTER DEFAULT PRIVILEGES IN SCHEMA alg
    GRANT SELECT, INSERT, UPDATE ON TABLES TO rice_alg;

-- 不显式授予 DROP TABLE / TRUNCATE 即为禁止
```

---

## 4. 灰度升级顺序（阶段 0–8）

以下阶段**有序执行**，每阶段完成并验收后才进入下一阶段。

---

### 阶段 0 — 当前线上无数据库版本保持运行

**操作**：无操作。现有线上服务继续以无数据库模式运行。

**验收**：服务正常，无需任何改动。

---

### 阶段 1 — 准备 PostgreSQL 数据库

```sql
-- 超级用户执行
CREATE DATABASE rice_algorithms_runtime;
```

**验收**：可以 `psql` 连接 `rice_algorithms_runtime` 数据库。

---

### 阶段 2 — 创建独立数据库用户和权限

```sql
-- 见 §3.2
CREATE USER rice_alg WITH PASSWORD '...';
GRANT CONNECT ON DATABASE rice_algorithms_runtime TO rice_alg;
-- 等初始化完成后再授予 alg.* 权限
```

**验收**：`rice_alg` 用户可以连接数据库，但暂无 schema 权限（初始化后授权）。

---

### 阶段 3 — 部署新版代码，不设置 RICE_ALGORITHMS_DATABASE_URL

```bash
# 部署新版 rice-algorithms 代码到所有服务
# 不设置 RICE_ALGORITHMS_DATABASE_URL
# 服务以 no-op 模式运行，行为与升级前完全一致
```

**验收标准**：

- 所有算法服务正常响应，API 返回值与升级前一致
- 日志中**无** `algorithm_runtime` 相关报错
- 日志中**无** `RICE_ALGORITHMS_DATABASE_URL` 相关 warning
- no-op 模式确认：运行 `python scripts/smoke_postgres_runtime.py` 的第 14 项检查（不设 URL → bypass 返回 None）

---

### 阶段 4 — 在测试环境初始化 DB

```bash
# 测试环境设置连接串并初始化
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@test-db:5432/rice_algorithms_runtime" \
    python scripts/init_algorithm_runtime_db.py
```

**验收标准**：`init_algorithm_runtime_db.py` 全部 7 项检查 PASS。

```bash
# 独立健康检查确认
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/check_algorithm_runtime_db.py
```

**验收标准**：`check_algorithm_runtime_db.py` 全部 8 项检查 PASS。

---

### 阶段 5 — 在测试环境运行所有 smoke 测试

```bash
# PostgreSQL runtime smoke（11 张表、生命周期、失败路径、no-op）
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/smoke_postgres_runtime.py

# 五算法服务级 bypass 写库验证
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/smoke_four_algorithm_services.py

# 离线契约验证（无 DB 依赖）
python scripts/validate_summary_payloads.py
python scripts/smoke_result_bundle_contract.py
```

**验收标准**：所有 smoke 脚本输出全部 PASS，exit 0。

---

### 阶段 6 — 线上灰度开启 DB runtime

在生产环境，按以下顺序逐服务灰度开启。每个服务开启后观察 10–30 分钟，确认无异常后继续下一个。

#### 6a. 先：栽培方案服务

```bash
# 设置环境变量 RICE_ALGORITHMS_DATABASE_URL 并重启栽培方案服务
```

观察指标：

- 日志出现 `Algorithm runtime DB engine initialized`
- 日志**无** `Failed to initialize algorithm runtime DB engine`
- 日志**无** `bypass_*` 相关 warning
- `alg.algorithm_jobs` 表有新行写入，`algorithm_key = 'rice_cultivation_plan'`

#### 6b. 再：RGB 处方服务

```bash
# 设置环境变量 RICE_ALGORITHMS_DATABASE_URL 并重启 RGB 处方服务
```

观察同上，`algorithm_key = 'rgb_fertilizer_prescription'`。

#### 6c. 再：UAV 多光谱 worker

```bash
# 设置环境变量 RICE_ALGORITHMS_DATABASE_URL 并重启 UAV worker
```

观察同上，`algorithm_key = 'uav_multispectral_fertilizer_prescription'`。

#### 6d. 再：卫星遥感 worker

```bash
# 设置环境变量 RICE_ALGORITHMS_DATABASE_URL 并重启卫星 worker
```

观察同上，`algorithm_key = 'satellite_fertilizer_prescription'`。

#### 6e. 最后：生育期预测服务（可选）

> **说明**：`rice_phenology_prediction` 第一阶段保持轻量直接调用，**不强制**在此阶段接入 runtime DB。
> 如需接入，设置 `RICE_ALGORITHMS_DATABASE_URL` 并重启 `rice-phenology` 服务。
> 不接入不影响该服务的正常运行，也不影响其他四个异步算法服务。

---

### 阶段 7 — rice_agent_system 部署后运行 HTTP smoke

`rice_agent_system` 侧的 P1-29C ingest-summary 接口部署完成后：

```bash
RICE_AGENT_SYSTEM_BASE_URL=https://agent.internal \
RICE_AGENT_SYSTEM_INTERNAL_TOKEN=<prod-token> \
    python scripts/smoke_ingest_summary_http.py
```

`smoke_ingest_summary_http.py` 验证项：

- 四个 fixture payload 被接收（2xx）
- 业务侧 `result_id` ≠ 算法侧 `job_id`（两个系统 ID 不等价）
- safety 字段保留（`blocked_actions`、`limitations`、`numeric_result_allowed`、`review_required`）
- 伪装成功的 failed-job payload 被拒绝（4xx）
- 响应 body 不含 `storage_uri`、raw 本地路径、localhost URL

**验收标准**：smoke 脚本所有 HTTP 检查 PASS。

---

### 阶段 8 — 宣布联动完成

**全链路通过条件**（全部满足后才宣布完成）：

- [ ] 阶段 5 所有 smoke 全部 PASS
- [ ] 阶段 6 所有四个异步算法服务 DB 写入正常
- [ ] 阶段 7 HTTP smoke 全部 PASS
- [ ] `alg.algorithm_jobs`、`alg.algorithm_results`、`alg.result_bundles` 有真实生产数据写入
- [ ] `check_algorithm_runtime_db.py` 在生产 DB 上全部 PASS

**宣布**：算法 runtime DB + Results Registry 联动完成。

---

## 5. 服务重启清单

启用 DB 时，设置 `RICE_ALGORITHMS_DATABASE_URL` 后需要重启以下服务。

| 服务 | algorithm_key | 服务类型 | 备注 |
| --- | --- | --- | --- |
| algorithm_hub | — | HTTP 管理服务 | 负责服务注册和健康探测 |
| 栽培方案服务 | `rice_cultivation_plan` | HTTP + 异步任务 | 最先重启 |
| RGB 处方服务 | `rgb_fertilizer_prescription` | HTTP + 异步任务 | 第二 |
| UAV 多光谱 worker | `uav_multispectral_fertilizer_prescription` | 后台 worker | 第三 |
| 卫星遥感 worker | `satellite_fertilizer_prescription` | 后台 worker | 第四 |
| 生育期预测服务 | `rice_phenology_prediction` | HTTP + 同步请求 | **第一阶段不强制** |

> **rice-phenology 特别说明**：第一阶段 `rice_phenology_prediction` 保持轻量直接调用，不强制在启用 DB runtime 时接入。若不设置 `RICE_ALGORITHMS_DATABASE_URL`，phenology 服务运行完全正常，不产生任何错误。如后续决定接入，仅需设置环境变量并重启服务即可，无代码改动。

推荐重启顺序：先重启后台 worker（无用户请求依赖），再重启 HTTP 服务。
每个实例重启后确认日志中出现 `Algorithm runtime DB engine initialized`。

---

## 6. 回滚方案

### 场景 1 — 新版代码启动异常

**症状**：服务启动失败（进程崩溃、健康检查失败、API 无响应）。

**操作**：

```bash
# 回滚到上一个容器镜像
kubectl set image deployment/<service> <container>=<prev-image>

# 或回滚到上一个 git commit
git revert HEAD
# 重新部署
```

**说明**：这类问题通常与 `RICE_ALGORITHMS_DATABASE_URL` 无关（代码问题）。回滚代码即可，DB 数据无需处理。

---

### 场景 2 — 算法本身正常但 DB 写入异常

**症状**：算法任务正常完成、API 正常响应，但日志中出现 `bypass_*` 相关 warning，`alg.algorithm_jobs` 无新行写入。

**操作（零停机回滚到 no-op 模式）**：

```bash
# 取消设置环境变量后滚动重启
unset RICE_ALGORITHMS_DATABASE_URL
# 或在部署平台删除该 secret/env，触发滚动重启
```

重启后引擎不会初始化，所有 `bypass_*` 调用直接返回 None。
**算法任务不受影响，DB 中已有数据保留不变。**

回滚后验证 no-op 模式：

```bash
python scripts/smoke_result_bundle_contract.py
# 最后一行应显示：All contract checks satisfied.
```

---

### 场景 3 — 数据库 schema 初始化失败

**症状**：`init_algorithm_runtime_db.py` 或 `check_algorithm_runtime_db.py` 报 FAIL，`alg` schema 或部分表不存在。

**操作**：

```bash
# 不启用 RICE_ALGORITHMS_DATABASE_URL（保持 no-op 模式）
# 调查初始化失败原因（权限问题、网络问题、驱动版本）
# 修复后重新执行（脚本是幂等的，重复执行安全）
python scripts/init_algorithm_runtime_db.py
```

常见原因：

- `rice_alg` 用户无 `CREATE SCHEMA` 权限 → 需使用有 DDL 权限的账号初始化
- asyncpg 驱动未安装 → `pip install asyncpg`
- 数据库不可达 → 检查网络和连接串

---

### 场景 4 — ingest-summary live smoke 失败

**症状**：`smoke_ingest_summary_http.py` HTTP 检查失败（4xx/5xx、连接拒绝、字段缺失）。

**操作**：

- **不影响算法主流程**：算法任务完成、`alg.*` 写入、`summary.json` 生成均正常
- 暂停跨仓联动，继续保持 result bundle 本地生成
- 排查 `rice_agent_system` ingest-summary 端口 / 认证 / payload 格式问题
- 修复后重新运行 `smoke_ingest_summary_http.py`

> **重要**：failed-job payload 被系统侧拒绝（4xx）是**预期行为**，不算 smoke 失败。

---

## 7. 迁移幂等性说明

`migrations/001_alg_schema.sql` 可以**安全地重复执行**：

- 全部使用 `CREATE TABLE IF NOT EXISTS`
- 全部使用 `CREATE INDEX IF NOT EXISTS`
- `algorithm_services` seed 使用 `ON CONFLICT (algorithm_key) DO UPDATE`
- 无 `DROP TABLE`，无 `TRUNCATE`，无 `ALTER TABLE DROP COLUMN`

`init_algorithm_runtime_db.py` 同样幂等：重复执行不报错，seed 行存在则更新 `display_name`、`service_name` 等非关键字段。

---

## 8. 安全边界（必读）

以下约束在整个部署和运行期间必须遵守：

- **不要**把算法侧 `job_id` / `report_id` 当作 `rice_agent_system` 的业务 `result_id`
- **不要**把 failed job 包装成 success summary 传给 ingest-summary
- **不要**把 `storage_uri`、raw 本地路径、`localhost` URL、`internal_base_url` 暴露给前端或 ingestion 层
- **不要**把算法结果自动变成施肥记录、农事记录或产量记录
- `numeric_result_allowed=false` 的结果只能作为解释性分析或需复核结果，不得作为正式执行处方
- 算法侧不写入 `rice_agent_system` 的任何业务主数据（`user_id` / `org_id` / `farm_id`）

---

## 9. 上线前风险项

| 风险 | 影响 | 行动项 |
| --- | --- | --- |
| `storage_uri` 为本地路径 | 多实例部署时文件丢失 | 接入 MinIO / S3，URI 改为 `s3://` 格式 |
| 生产凭据硬编码 | 凭据泄露 | smoke 脚本默认连接串仅用于本地测试，生产通过 secret 注入 |
| 无备份策略 | 审计数据丢失 | 配置 `pg_dump` 定期备份 |
| 多实例连接池超限 | 连接拒绝 | 引入 PgBouncer 或调整 `pool_size` |
| 时区不一致 | 时间戳偏移 | 确认 DB server 和应用均为 UTC |
| `create_all` 缺少 CHECK 约束 | 状态字段无约束 | 生产始终通过 `init_algorithm_runtime_db.py` 或 SQL 文件初始化 |

---

## 快速参考

```bash
# ── 初始化（仅需一次，幂等） ──────────────────────────────
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/init_algorithm_runtime_db.py

# ── 健康检查（只读） ──────────────────────────────────────
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/check_algorithm_runtime_db.py

# ── DB 结构 + 生命周期验证 ────────────────────────────────
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/smoke_postgres_runtime.py

# ── 五算法服务级 bypass 验证 ──────────────────────────────
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/smoke_four_algorithm_services.py

# ── 离线契约验证（无 DB 依赖） ────────────────────────────
python scripts/validate_summary_payloads.py
python scripts/smoke_result_bundle_contract.py

# ── 跨仓 HTTP smoke（需 rice_agent_system 在线）─────────
RICE_AGENT_SYSTEM_BASE_URL=https://... \
RICE_AGENT_SYSTEM_INTERNAL_TOKEN=... \
    python scripts/smoke_ingest_summary_http.py

# ── 外部系统接入 API smoke（需 algorithm_hub 在线）───────
RICE_ALG_HUB_BASE_URL=http://127.0.0.1:33456 \
RICE_EXTERNAL_API_KEY=your_key \
    python scripts/smoke_external_algorithm_api.py

# ── 回滚到 no-op 模式（零停机）───────────────────────────
unset RICE_ALGORITHMS_DATABASE_URL
# 重启对应服务（滚动重启或触发平台 redeploy）
```

---

## 10. 外部系统接入部署顺序

适用场景：外部业务系统（第三方平台、稷元·知稻智能体等）首次接入水稻算法 API 能力。

> **前提**：完成上方第 4–8 节（runtime DB 部署 + 五算法服务 smoke 全部 PASS）。

---

### 步骤 1 — 部署新版代码，验证 no-op 模式

```bash
# 部署最新 rice-algorithms 代码到所有服务
# 不设置 RICE_ALGORITHMS_DATABASE_URL
```

**验收**：所有算法服务正常响应，日志无 `algorithm_runtime` 相关报错。

---

### 步骤 2 — 准备 rice_algorithms_runtime 数据库

```sql
-- 超级用户执行（如尚未创建）
CREATE DATABASE rice_algorithms_runtime;
CREATE USER rice_alg WITH PASSWORD 'CHANGE_ME';
GRANT CONNECT ON DATABASE rice_algorithms_runtime TO rice_alg;
```

**验收**：`rice_alg` 账号可连接 `rice_algorithms_runtime`。

---

### 步骤 3 — 设置 RICE_ALGORITHMS_DATABASE_URL

在生产/测试环境的 secret 管理中注入：

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime"
```

> **不要把连接串写入代码或提交到 git。**

---

### 步骤 4 — 初始化数据库 schema

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/init_algorithm_runtime_db.py
```

**验收**：全部 7 项 PASS，schema、表、索引、seed 行均就绪。

---

### 步骤 5 — 执行健康检查

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/check_algorithm_runtime_db.py
```

**验收**：全部 8 项 PASS，包括 safety columns 默认值正确。

---

### 步骤 6 — 重启四个异步算法服务 / worker

按顺序重启（先 worker 后 HTTP 服务）：

1. 栽培方案服务（`rice_cultivation_plan`）
2. RGB 处方服务（`rgb_fertilizer_prescription`）
3. UAV 多光谱 worker（`uav_multispectral_fertilizer_prescription`）
4. 卫星遥感 worker（`satellite_fertilizer_prescription`）

每个服务重启后确认日志出现 `Algorithm runtime DB engine initialized`。

---

### 步骤 7 — 生育期服务确认（不强制接 runtime DB）

```bash
# 如生育期服务已部署，确认以下三个端点可用：
curl https://phenology.rice.vin/api/health
curl https://phenology.rice.vin/api/manifest
# POST /api/predict 可同步调用（见 docs/external_algorithm_api_integration.md）
```

> **说明**：`rice_phenology_prediction` 第一阶段保持轻量同步调用，**不强制**接入 runtime DB。
> 生育期服务无需设置 `RICE_ALGORITHMS_DATABASE_URL`，也无需重启。

---

### 步骤 8 — 执行四算法服务级 bypass smoke

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/smoke_four_algorithm_services.py
```

**验收**：所有算法 bypass 写库验证全部 PASS，包括：

- job → running → succeeded 生命周期
- safety fields 正确（`numeric_result_allowed=false`, `review_required=true`）
- 失败路径正确写入 `error_code` / `error_message`
- no-op 模式（不设 URL → bypass 返回 None）

---

### 步骤 9 — 配置外部系统 API Key

在 algorithm_hub 服务的环境变量中设置：

```bash
RICE_EXTERNAL_API_KEY="发放给外部部门的 Key，建议格式：ricekey_<random32hex>"
```

> **Key 管理建议**：每个外部系统/部门使用独立 Key，便于独立吊销；
> Key 长度不低于 32 字符，使用加密安全随机数生成；
> Key 不能包含敏感业务信息；
> 生产 Key 通过 secret 注入，不写入代码或配置文件。

重启 algorithm_hub：

```bash
# 确认日志无 "RICE_EXTERNAL_API_KEY not set — external API running in open mode"
```

---

### 步骤 10 — 执行外部 API smoke

```bash
# 本地 / 测试环境
RICE_ALG_HUB_BASE_URL=http://127.0.0.1:33456 \
RICE_EXTERNAL_API_KEY=your_test_key \
    python scripts/smoke_external_algorithm_api.py \
    --cultivation-url http://127.0.0.1:18001 \
    --rgb-url http://127.0.0.1:18256 \
    --uav-url http://127.0.0.1:18255 \
    --satellite-url http://127.0.0.1:24255 \
    --phenology-url http://127.0.0.1:19094

# 仅测试 Hub manifest + artifact 安全边界（不需要算法服务在线）
RICE_ALG_HUB_BASE_URL=http://127.0.0.1:33456 \
RICE_EXTERNAL_API_KEY=your_test_key \
    python scripts/smoke_external_algorithm_api.py
```

**验收标准**（全部满足）：

- [ ] `GET /api/external/manifest` 返回五个算法能力，所有 algorithm_key 存在
- [ ] `rice_phenology_prediction` 的 `recommended_for_current_round=false`
- [ ] 四个异步算法的 `recommended_for_current_round=true`
- [ ] 所有 `numeric_result_allowed=false`，所有 `review_required=true`
- [ ] 响应不含 `storage_uri`、本地路径、`localhost`、`internal_base_url`
- [ ] 错误 Key → HTTP 401
- [ ] 无效 `artifact_id` → HTTP 404 / 503（非 200）

---

### 步骤 11 — 给外部部门发放 API Key 和测试 base_url

向外部部门发放：

| 项目                          | 内容                                          |
|-------------------------------|-----------------------------------------------|
| API Key                       | `ricekey_<随机>`                              |
| 测试 base_url（Algorithm Hub）| `https://hub-test.rice.vin`                   |
| 测试 cultivation base_url     | `https://cultivation-test.rice.vin`           |
| 接入文档                      | `docs/external_algorithm_api_integration.md`  |
| 示例 Fixture                  | `fixtures/external_api_examples/`             |

> 外部部门应在测试环境完成全流程验证后，再切换到生产 base_url 和生产 API Key。

---

### 步骤 12 — 灰度切换到正式环境

1. 将外部部门的 base_url 切换到生产地址
2. 更换为生产环境 API Key
3. 确认生产环境 `RICE_EXTERNAL_API_KEY` 已设置且与发放的 Key 一致
4. 验收：外部部门使用生产 Key 成功调用 `/api/external/manifest`

---

### 外部接入 smoke 快速参考

```bash
# ── 仅 manifest + security 检查（算法服务不在线也可跑） ───
RICE_ALG_HUB_BASE_URL=http://127.0.0.1:33456 \
RICE_EXTERNAL_API_KEY=key \
    python scripts/smoke_external_algorithm_api.py

# ── 包含四服务任务提交 + 生育期预测全链路 ────────────────
RICE_ALG_HUB_BASE_URL=... RICE_EXTERNAL_API_KEY=key \
    python scripts/smoke_external_algorithm_api.py \
    --include-phenology \
    --cultivation-url ... --rgb-url ... --uav-url ... --satellite-url ... --phenology-url ...

# ── 跳过生育期服务检查 ────────────────────────────────────
    python scripts/smoke_external_algorithm_api.py --skip-phenology ...

# ── 未配置 hub URL → 直接 SKIP，不报错 ───────────────────
python scripts/smoke_external_algorithm_api.py
```
