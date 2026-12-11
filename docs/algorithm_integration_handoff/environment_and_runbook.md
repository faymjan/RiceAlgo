# 环境与运行手册

## 已审计环境

- Windows，工作目录 `E:\A-PL\rice-algorithms`。
- Python 3.12.3，解释器 `G:\PL\Python\anaconda3\python.exe`；审计时没有激活项目虚拟环境。`rice-algorithms-env/` 仅保存非敏感 `.env` 模板，不是虚拟环境。
- Java 26.0.1；生育期服务启动时编译 `java_core/RiceDeve.java`。
- 依赖按各目录 `requirements.txt` 安装。当前环境具备 FastAPI、Rasterio/GDAL Python 绑定、GeoPandas、Shapely、PyProj、NumPy、SciPy、scikit-learn、OpenCV、Torch、SAM、pystac-client、Redis/RQ 等；未安装 Celery、JPype。
- 生育期另有 Dockerfile/compose；聚合 `algorithm_hub/` 和运行时数据库有 Docker 配置。栽培可用 Redis 保存任务，也可在明确开启 `ALLOW_LOCAL_TASK_STORE=1` 时本地保存。RGB/无人机/卫星支持进程内任务回退；这不是生产级持久队列。

不得在日志或文档记录密钥值。环境变量位置为 `rice-algorithms-env/*.env`、各服务 `.env.example`；涉及天气、地图、DJI、STAC、Redis、输出目录和允许路径。

## 启动

```powershell
cd E:\A-PL\rice-algorithms\cultivation_algorithm
$env:ALLOW_LOCAL_TASK_STORE='1'
python -m uvicorn main:app --host 0.0.0.0 --port 18001

cd E:\A-PL\rice-algorithms\rice_phenology_algorithm
$env:SMART_PORT='19094'
python main.py

cd E:\A-PL\rice-algorithms\rgb_fertilizer
python -m uvicorn web_app:app --host 0.0.0.0 --port 18256

cd E:\A-PL\rice-algorithms\uav_multispectral_fertilizer
python -m uvicorn web_app:app --host 0.0.0.0 --port 18255

cd E:\A-PL\rice-algorithms\satellite_fertilizer
python -m uvicorn web_app:app --host 0.0.0.0 --port 24255
```

## 审计命令

```powershell
python -m pytest cultivation_algorithm\tests -q
python -m pytest rice_phenology_algorithm\tests\test_service.py -q
python -m pytest rgb_fertilizer\tests -q
python -m pytest uav_multispectral_fertilizer\tests -q
python -m pytest satellite_fertilizer\tests -q
python -m pytest scripts\tests\test_algorithm_golden_cases.py -q
```

真实调用分别使用黄金目录 README 所列的 HTTP 请求。固定文件引用均为仓库相对路径。运行前检查文件 SHA-256、CRS、波段说明和 AOI 覆盖；运行后检查 HTTP/退出码、结构化状态、质量警告、产物存在性和校验值。外部 STAC/天气执行必须另行确认网络、凭证和数据外发授权。

## 复现判定

允许 task_id、report_id、时间戳、日志、输出目录变化；核心数值、阶段日期、等级费率、质量判定和空间覆盖应一致。浮点栅格比较使用相同 mask 下的统计量和容差，不用二进制文件完全一致替代业务一致性。
