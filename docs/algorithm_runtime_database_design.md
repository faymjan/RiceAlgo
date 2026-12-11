# Algorithm Runtime Database 设计文档

## 1. 为什么需要算法运行库

当前四个异步算法服务（cultivation_algorithm、rgb_fertilizer、uav_multispectral_fertilizer、satellite_fertilizer）的任务状态全部保存在进程内存（ProgressManager）或 Redis 中。这带来以下问题：

- **无持久化**：服务重启后任务历史丢失，无法追溯历史任务。
- **无跨服务聚合**：algorithm_hub 无法统一查询所有服务的历史任务。
- **无审计轨迹**：无法记录任务从提交到完成的完整事件序列。
- **输出文件 metadata 分散**：各服务自行管理输出路径，无统一索引。
- **服务版本不可追踪**：无法记录某次任务由哪个版本的服务执行。

算法运行库（`rice_algorithm_runtime`）解决上述问题，同时**严格限定在算法侧**，不承担任何业务主数据职责。

---

## 2. 边界：rice_algorithm_runtime vs rice_agent_platform

| 维度 | rice_algorithm_runtime | rice_agent_platform |
|---|---|---|
| 职责 | 记录算法任务运行状态、事件、输出文件 metadata、服务版本 | 管理用户、组织、农场、田块、权限、业务流程 |
| 数据库 | `rice_algorithm_runtime`（PostgreSQL） | `rice_agent_platform`（独立库） |
| 连接方向 | 算法服务写入 → 平台通过 API 读取结果 | 平台后端写入自己的业务库 |
| 用户/权限 | **不存储**，不做 RBAC 判断 | 完整的用户/组织/权限体系 |
| 农场/田块 | **不存储** | 完整的农场/田块主数据 |
| 大文件 | 只存路径、URL、checksum、size（metadata） | 不直接管理算法输出文件 |

**硬性约束**：

1. `rice-algorithms` 代码库**不连接、不写入** `rice_agent_platform` 数据库。
2. `algorithm_hub` **不连接、不写入** `rice_agent_platform` 数据库。
3. 平台后端**不直接访问** `rice_algorithm_runtime` 数据库，只通过算法服务 API 获取结果。

---

## 3. 数据流

```
稻作管理平台后端 (rice_agent_platform)
    │
    │  POST /api/start-prescription  (携带 caller_task_id)
    ▼
algorithm_hub / 算法服务
    │
    ├─ 写入 algorithm_jobs (status=pending)
    ├─ 执行算法计算
    ├─ 写入 algorithm_job_events (进度事件)
    ├─ 写入 algorithm_output_files (输出文件 metadata)
    └─ 更新 algorithm_jobs (status=success/error)
    │
    │  GET /api/progress/{task_id}  →  返回 task_id / progress / result_metadata / output_files
    ▼
稻作管理平台后端
    │
    └─ 把算法返回结果登记到 rice_agent_platform 业务库
```

**关键原则**：算法服务只负责计算和记录运行状态，平台后端负责把结果关联到业务实体（农场、田块、用户）。

---

## 4. task_id 映射关系

| 字段 | 含义 | 所在位置 |
|---|---|---|
| `downstream_task_id` | 算法侧任务 ID，由算法服务生成（UUID） | `algorithm_jobs.id` |
| `registry_task_id` | 平台侧任务 ID，由平台后端生成并传入 | `algorithm_jobs.caller_task_id` |

平台后端在调用算法服务时传入 `caller_task_id`（即 `registry_task_id`），算法服务返回 `downstream_task_id`。平台后端用 `downstream_task_id` 轮询进度，最终把结果写回平台业务库时用 `registry_task_id` 关联业务记录。

---

## 5. 算法运行库不做业务权限判断

- 算法服务接收到请求后直接执行，不验证调用方的用户身份或权限。
- 权限控制由平台后端在调用算法服务之前完成。
- 算法运行库中的 `caller_system` 字段仅用于审计追踪（记录是哪个系统调用的），不用于鉴权。

---

## 6. 算法运行库不存用户、组织、农场、田块主数据

`algorithm_jobs` 表中**不包含**以下字段：

- `user_id` / `org_id`
- `farm_id` / `field_id`
- 任何业务实体的外键

如果平台需要把任务关联到业务实体，通过 `caller_task_id` 在平台业务库中维护映射关系。

---

## 7. 大文件处理策略

大文件（GeoTIFF、PDF、ZIP 等）**不直接进入 PostgreSQL**，只在 `algorithm_output_files` 表中保存：

- `file_path`：服务器本地路径或对象存储路径
- `download_url`：可供下载的 URL（可为空，由服务动态生成）
- `checksum`：SHA-256 或 MD5，用于完整性校验
- `size_bytes`：文件大小

---

## 8. 第一阶段表设计

### 8.1 algorithm_jobs

记录每次算法任务的完整生命周期。

```sql
CREATE TABLE algorithm_jobs (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    algorithm_id     VARCHAR(64)  NOT NULL,          -- 'cultivation' | 'rgb' | 'uav' | 'satellite'
    caller_system    VARCHAR(128),                    -- 调用方标识，如 'rice_agent_platform'
    caller_task_id   VARCHAR(256),                   -- 平台侧 registry_task_id（可为空）
    status           VARCHAR(32)  NOT NULL DEFAULT 'pending',
                                                     -- pending | running | success | error | cancelled
    progress_pct     SMALLINT     NOT NULL DEFAULT 0, -- 0-100
    request_json     JSONB,                           -- 算法请求参数（脱敏后，不保存业务主数据 ID）
    input_file_path  TEXT,                            -- 主输入文件路径
    output_dir       TEXT,                            -- 输出目录路径
    result_metadata_json JSONB,                      -- 算法结果摘要
    error_message    TEXT,                            -- 错误信息
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    started_at       TIMESTAMPTZ,
    finished_at      TIMESTAMPTZ
);

CREATE INDEX idx_algorithm_jobs_algorithm_id ON algorithm_jobs(algorithm_id);
CREATE INDEX idx_algorithm_jobs_status       ON algorithm_jobs(status);
CREATE INDEX idx_algorithm_jobs_caller_task  ON algorithm_jobs(caller_task_id) WHERE caller_task_id IS NOT NULL;
CREATE INDEX idx_algorithm_jobs_created_at   ON algorithm_jobs(created_at DESC);
```

### 8.2 algorithm_job_events

记录任务生命周期中的关键事件，构成完整审计轨迹。

```sql
CREATE TABLE algorithm_job_events (
    id           BIGSERIAL    PRIMARY KEY,
    job_id       UUID         NOT NULL REFERENCES algorithm_jobs(id) ON DELETE CASCADE,
    event_type   VARCHAR(64)  NOT NULL,  -- 'status_change' | 'progress' | 'error' | 'log' | 'output_ready'
    status       VARCHAR(32),            -- 事件发生时的任务状态
    message      TEXT,
    payload_json JSONB,
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_job_events_job_id    ON algorithm_job_events(job_id);
CREATE INDEX idx_job_events_created   ON algorithm_job_events(job_id, created_at DESC);
```

### 8.3 algorithm_output_files

记录任务产出的文件 metadata，不存文件内容。

```sql
CREATE TABLE algorithm_output_files (
    id           BIGSERIAL    PRIMARY KEY,
    job_id       UUID         NOT NULL REFERENCES algorithm_jobs(id) ON DELETE CASCADE,
    file_type    VARCHAR(64),            -- 'prescription_tiff' | 'report_pdf' | 'result_zip' | 'preview_png' 等
    file_name    VARCHAR(512) NOT NULL,
    file_path    TEXT         NOT NULL,  -- 本地路径或对象存储路径
    download_url TEXT,                   -- 可选，供外部下载
    size_bytes   BIGINT,
    checksum     VARCHAR(128),           -- SHA-256 hex
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_output_files_job_id ON algorithm_output_files(job_id);
```

### 8.4 algorithm_services

记录各算法服务的版本和 manifest 信息，由 algorithm_hub 定期更新。

```sql
CREATE TABLE algorithm_services (
    id              BIGSERIAL    PRIMARY KEY,
    algorithm_id    VARCHAR(64)  NOT NULL UNIQUE,  -- 'cultivation' | 'rgb' | 'uav' | 'satellite'
    service_name    VARCHAR(128) NOT NULL,
    service_type    VARCHAR(64),
    base_url        TEXT,
    version         VARCHAR(64),
    manifest_json   JSONB,
    health_status   VARCHAR(32)  NOT NULL DEFAULT 'unknown',  -- 'online' | 'offline' | 'unknown'
    last_checked_at TIMESTAMPTZ,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
```

---

## 9. 环境变量配置

| 变量 | 说明 | 默认值 |
|---|---|---|
| `ALGORITHM_RUNTIME_DATABASE_URL` | PostgreSQL DSN，如 `postgresql+asyncpg://user:pass@host:5432/rice_algorithm_runtime` | 空（禁用持久化） |

**降级策略**：未配置 `ALGORITHM_RUNTIME_DATABASE_URL` 时，`RuntimeStore` 自动降级为 no-op 模式，所有写入操作静默跳过，算法服务按原逻辑运行，不影响现有功能。数据库连接失败时同样降级，不导致服务启动失败。

---

## 10. 模块结构

```
algorithm_runtime/
├── __init__.py          # 导出 RuntimeStore, get_runtime_store
├── models.py            # SQLAlchemy ORM 模型（4 张表）
├── db.py                # 数据库引擎初始化，支持 async + 降级
├── repository.py        # CRUD 操作（JobRepository）
└── runtime_store.py     # 高层接口，供算法服务调用

algorithm_runtime/tests/
├── __init__.py
└── test_runtime_store.py
```

`RuntimeStore` 是算法服务唯一需要导入的接口，屏蔽底层 ORM 细节。

写入 `request_json`、`payload_json`、`result_metadata_json` 前应先做最小脱敏：丢弃 `user_id`、`org_id`、`organization_id`、`farm_id`、`field_id` 等业务主数据标识。运行库允许保存算法参数、输入文件路径、输出目录、进度和结果摘要，但不把平台业务实体 ID 作为运行库事实来源。

---

## 11. 与现有 API 的兼容性

本模块**不修改**现有 API 端点：

- `GET /api/health` — 不变
- `GET /api/version` — 不变
- `GET /api/manifest` — 不变
- `GET /api/progress/{task_id}` — 不变，进度数据仍由 ProgressManager/Redis 提供

算法运行库是**旁路写入**：在任务状态变更时额外写入数据库，不替换现有进度管理机制。

---

## 12. 后续演进（不在本阶段实现）

- algorithm_hub 定期同步 algorithm_services 表（健康状态、manifest）
- 平台后端通过 algorithm_hub 的聚合 API 查询历史任务（不直连算法运行库）
- 输出文件迁移到对象存储（MinIO / S3），`download_url` 改为预签名 URL
- 任务超时自动标记为 error
