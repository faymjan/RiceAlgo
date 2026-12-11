# rice-phenology-algorithm

水稻生育期预测算法服务。基于 RiceDeve.java 逐日模拟模型，封装为独立 HTTP 服务。

---

## 算法来源

- **原始文件**：`RiceDeve.java`，老师提供，2020 年编写
- **算法原理**：基于温度响应函数（Beta 函数）和光周期响应函数，逐日累积生理发育时间（PDT），触发各生育期阈值
- **核心逻辑未修改**：`java_core/RiceDeve.java` 与老师原始文件逻辑完全一致

---

## 验证状态

### 第一阶段：工程验证（已完成）

- RiceDeve.java 完整，320 行，javac 编译通过，零错误零警告
- 无第三方依赖，只需 JDK
- smoke test 可调用，耗时 < 5ms

### 第二阶段：宜兴完整数据验证（已完成）

- 气象数据：江苏宜兴站，5234 天，2000-2014 年逐日完整数据
- 参考结果：simulate.csv，12 年（2000-2011）C# 工具参考值
- 结果：12 年全部触发，8 个阶段 100% 在 ±1 天以内，成熟期最大差 4 天
- 结论：**ready_for_service_wrapper**
- 详细报告：`E:\A-PL\RiceDeve\docs\rice_deve_java_yixing_validation.md`

### 第三阶段：服务封装（已完成）

- FastAPI HTTP 服务 + Java CLI subprocess 调用
- 提供 `/api/health`、`/api/version`、`/api/manifest`、`/api/predict`
- 默认端口：**19094**

### 第四阶段：注册到 algorithm_hub + rice-agent-backend gateway（已完成）

- 已注册到 `algorithm_hub` 作为第 5 个服务
- rice-agent-backend 通过 `POST /api/algorithms/rice-phenology` 调用
- 外部域名：`https://phenology.rice.vin`（Nginx 反向代理 → 127.0.0.1:19094）
- `numeric_result_allowed` 始终为 `false`，大模型不能伪造生育期日期

---

## 当前限制

| 限制 | 说明 |
|------|------|
| 单站点验证 | 仅完成江苏宜兴单站点 12 年验证，不代表全国通用 |
| 直播稻路径 | 仅完成直播稻路径验证，移栽稻路径需补充验证 |
| 品种参数 | 品种参数来源不明时必须标记 `needs_parameter_confirmation` |
| 大模型限制 | 大模型不能伪造生育期日期，必须调用本服务获取结果 |
| 生产使用 | 结果不能直接作为最终农事处方，需结合业务规则和人工复核 |

---

## 目录结构

```
rice_phenology_algorithm/
├── main.py                    # FastAPI 服务主体
├── requirements.txt
├── Dockerfile                 # Docker 镜像构建
├── docker-compose.yml         # 独立 Docker Compose（只启动本服务）
├── .dockerignore
├── nginx_template.conf        # Nginx 反向代理模板（脱敏，不含证书）
├── README.md
├── java_core/
│   ├── RiceDeve.java          # 算法核心（来自老师，未修改）
│   ├── RiceDeveRunner.java    # Java CLI wrapper
│   └── org/netcia/cropgrow/   # 编译包目录（运行时自动生成，不提交）
└── tests/
    └── test_service.py        # 接口测试
```

---

## 启动方式

### Docker（部署时再配置；当前本地不使用）

```powershell
Set-Location E:\A-PL\rice-algorithms\rice_phenology_algorithm

# 构建并启动（后台运行）
docker compose up -d --build

# 验证
curl http://127.0.0.1:19094/api/health
curl http://127.0.0.1:19094/api/version
curl http://127.0.0.1:19094/api/manifest

# 查看日志
docker compose logs -f

# 停止
docker compose down
```

镜像说明：

- 基础镜像：`python:3.11-slim` + `default-jdk-headless`（含 javac）
- Java 编译在容器首次启动时自动完成（lifespan hook）
- 端口映射：`127.0.0.1:19094:19094`（不对公网暴露）

### 直接运行（本地开发）

当前本地 Windows 开发环境直接在 PowerShell 中执行：

```powershell
Set-Location E:\A-PL\rice-algorithms\rice_phenology_algorithm

# 首次运行时安装依赖（需要 Python 3.10+，JDK 8+）
pip install -r requirements.txt

# 启动本地服务（http://127.0.0.1:19094）
$env:SMART_PORT = '19094'
python main.py
```

前置要求：JDK 8+（已在 Java 26 验证通过）

---

## 验证命令

```powershell
# 健康检查
curl http://127.0.0.1:19094/api/health
# 期望：{"code":200,"data":{"ok":true,"service":"rice-phenology-algorithm"},"msg":"服务正常"}

# 版本信息
curl http://127.0.0.1:19094/api/version

# 算法描述
curl http://127.0.0.1:19094/api/manifest

# 运行测试（不依赖运行中的服务，使用 TestClient）
Set-Location E:\A-PL\rice-algorithms\rice_phenology_algorithm
pytest tests/test_service.py -v
```

---

## 接口说明

### GET /api/health

```json
{"code":200,"data":{"ok":true,"service":"rice-phenology-algorithm"},"msg":"服务正常"}
```

### GET /api/version

返回服务版本、算法版本、Java 版本、验证状态。

### GET /api/manifest

返回完整算法描述，包括输入输出 schema、限制说明、验证状态。

### POST /api/predict

请求示例（宜兴 2000 年直播稻）：

```json
{
  "weather": {
    "dates": ["2000-01-01", "2000-01-02", "..."],
    "tmax":  [8.9, 7.3, "..."],
    "tmin":  [3.5, 3.1, "..."]
  },
  "dates": {
    "sowing_date": "2000-06-06",
    "transplanting_date": null
  },
  "variety_params": {
    "params": [2.5, 31.35, 30.6, 2.36, 8.09330709, 0.751, 0.905, 5.0, 0.42, 0.0, 0.0]
  },
  "metadata": {
    "region": "江苏宜兴",
    "year": 2000,
    "rice_type": "direct_seeded",
    "parameter_status": "needs_parameter_confirmation"
  }
}
```

品种参数顺序（double[11]）：

| 索引 | 参数 | 示例值 |
|------|------|--------|
| 0 | 播种深度 cm | 2.5 |
| 1 | 纬度 ° | 31.35 |
| 2 | 最适基点温度 OT ℃ | 30.6 |
| 3 | 温度敏感性 TS | 2.36 |
| 4 | 光周期敏感性 PS | 8.09 |
| 5 | 基本早熟性 IE | 0.751 |
| 6 | 基本灌浆期因子 FDF | 0.905 |
| 7 | 伸长节间数 | 5.0 |
| 8 | 花期热胁迫系数 | 0.42 |
| 9 | 移栽 GDD（直播填 0） | 0.0 |
| 10 | 移栽 PDT（直播填 0） | 0.0 |

响应示例：

```json
{
  "code": 200,
  "data": {
    "phenology_dates": {
      "sowing": "2000-06-06", "emergence": "2000-06-10",
      "transplanting": null, "tillering": "2000-07-16",
      "jointing": "2000-08-13", "booting": "2000-08-29",
      "heading": "2000-09-02", "flowering": "2000-09-05",
      "filling": "2000-09-15", "maturity": "2000-10-20"
    },
    "raw_stage_values": [2000158, 2000162, 0, 2000198, 2000226, 2000242, 2000246, 2000249, 2000259, 2000294],
    "elapsed_ms": 3,
    "warnings": [
      "直播稻无移栽期，transplanting 为 null，符合预期",
      "品种参数来源未经专家确认，结果仅供参考，不能直接用于生产决策"
    ],
    "validation_status": "ready_for_service_wrapper",
    "parameter_status": "needs_parameter_confirmation"
  },
  "msg": "预测成功"
}
```

---

## 接入架构

```
前端
  ↓ 只调用
rice-agent-backend (gateway)
  ↓ POST /api/algorithms/rice-phenology
rice-phenology-algorithm (本服务, 端口 19094)
  ↓ subprocess
Java CLI (RiceDeveRunner)
  ↓ 调用
RiceDeve.java (算法核心)
```

前端不能直连本服务。大模型只能解释结果，不能伪造生育期日期。
