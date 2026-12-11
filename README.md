# Rice Algorithms · Canonical Algorithm Services

**A standardized algorithm-service layer for intelligent agricultural applications.**  
**面向智慧农业应用的规范化专业算法服务层。**

Project Contributor · Algorithm Integration & Research Validation / 项目参与者 · 算法集成与研究验证

## Project overview | 项目概览

Rice Algorithms organizes professional agricultural computation into service interfaces, with standardized inputs, task lifecycles, result delivery, and artifact management. It supports downstream business applications and agent workflows.

Rice Algorithms 面向下游业务平台与智能体应用，将专业农业计算组织为算法服务，重点关注输入输出契约、任务执行状态、结果交付与可追溯产物管理。

## Service capabilities | 服务能力

| Capability / 能力 | Application / 应用 |
| --- | --- |
| Cultivation / 栽培 | Cultivation and fertilization planning / 栽培与施肥方案 |
| RGB / RGB 影像 | UAV RGB-based fertilizer analysis / 无人机 RGB 影像施肥分析 |
| Multispectral / 多光谱 | Multispectral imagery-based analysis / 多光谱影像施肥分析 |
| Satellite / 卫星 | Satellite remote-sensing analysis / 卫星遥感施肥分析 |
| Phenology / 生育期 | Weather and cultivar-based growth-stage estimation / 气象与品种相关生育期估计 |

## Architecture | 架构概览

```mermaid
flowchart LR
    C[Downstream application] --> I[Service contract]
    I --> V[Input validation]
    V --> T[Task lifecycle]
    T --> R[Algorithm runtime]
    R --> A[Result and artifacts]
    A --> C
```

**Stack:** Python · FastAPI · REST API · Redis · Raster processing · Automated testing

## My role | 本人贡献

I participated in algorithm service integration, structured interface requirements, parameter validation, task-state and result-delivery rules, artifact provenance review, and reproducibility and testing workflows.

我参与算法服务接入、标准化接口需求、参数校验、任务生命周期和结果交付规则梳理，以及产物来源核验、复现实验和测试验证流程。专业算法实现与科研成果属于团队协作范畴。

## Selected research milestone | 研究验证案例

A management-zoning research candidate was evaluated in an isolated development environment. Historical records dated 2026-11-28 document:

- 75 participating fields and six soil features.
- K-means K=2: two groups of 32 and 43 fields; frozen-label reproduction ARI=1.0.
- FCM: 75 parameter/seed combinations converged.

2026-11-28 的隔离研究记录包括：75 个参与田块、6 项土壤特征；K-means 的 K=2 两组规模为 32 与 43，冻结标签复现 ARI=1.0；FCM 的 75 组参数与随机种子组合成功收敛。

This is a research-only reproducibility milestone under specified conditions, not a claim of agronomic optimality, production prescription eligibility, or integration into the default branch.

该案例仅证明指定条件下的研究复现与软件验证，不代表农艺最优、生产处方可用或已合并到默认分支。

## Engineering focus | 工程重点

Consistent service contracts, controlled execution, artifact verification, reproducible evaluation, and memory-aware raster processing. / 统一服务契约、受控执行、产物核验、可复现评价与内存约束下的栅格处理。


---

## About this snapshot | 关于本快照

- **Source commit / 来源提交**: `0ca58bb518198ab8e6320a479746787ffed51008`
- **Source note / 来源说明**: 基于 origin/main（0ca58bb），与远端 HEAD 一致；未包含本地未发布的管理分区研究改动。
- **Type / 类型**: 独立脱敏源码快照（de-identified source snapshot），不含原仓 Git 历史、refs、Actions 或发布资产。原研发仓保持 Private。
- **Removed / 已剔除**: 真实环境文件（`.env`）、知识库原始 PDF/TIF、向量数据、真实业务/用户数据、内部截图、运维日志与受限科研资产。保留少量 UI 图标/背景素材（非数据）。
- **Scope / 范围**: 展示本人在系统集成、流程编排、工具契约、结果验证与算法服务规范化中的个人贡献；研究相关指标仅代表特定条件下的可复现记录，不代表科学有效性或生产农艺处方。
- **IP notice / 权属说明**: 源码公开由仓库所有者本人授权用于求职作品集展示；如涉及学校、导师或项目合作方的权属/专利约定，由作者自行确认并承担相应责任。

This snapshot is a portfolio showcase, not a production deployment source. / 本快照用于求职展示，不作为生产部署来源。
