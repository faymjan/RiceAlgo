# Rice Algorithms · Canonical Algorithm Services

**A standardized algorithm-service layer for intelligent agricultural applications.**  
**面向智慧农业应用的规范化专业算法服务层。**

Project Contributor · Algorithm Integration & Research Validation / 项目参与者 · 算法集成与研究验证

[![Stars](https://img.shields.io/github/stars/faymjan/rice-algorithms-public?style=for-the-badge)](https://github.com/faymjan/rice-algorithms-public/stargazers) [![Forks](https://img.shields.io/github/forks/faymjan/rice-algorithms-public?style=for-the-badge)](https://github.com/faymjan/rice-algorithms-public/network/members) [![Issues](https://img.shields.io/github/issues/faymjan/rice-algorithms-public?style=for-the-badge)](https://github.com/faymjan/rice-algorithms-public/issues) [![PRs](https://img.shields.io/github/issues-pr/faymjan/rice-algorithms-public?style=for-the-badge)](https://github.com/faymjan/rice-algorithms-public/pulls) ![License: see repo](https://img.shields.io/badge/license-see%20repo-lightgrey?style=for-the-badge)

> **For developers | 面向开发者**：一个「算法服务化」的规范化样例——统一输入输出契约、任务生命周期、产物来源与可复现实验，并含可跑的契约测试与合成 golden fixture。
> A service-oriented algorithm layer: standardized contracts, task lifecycle, artifact provenance and reproducible evaluation, with runnable contract tests and synthetic golden fixtures.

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

## Why this project matters / 值得关注的原因

- **Service contracts / 服务契约**：把栽培、RGB/多光谱/卫星遥感、生育期等专业计算统一为可校验的服务接口。
- **Runnable tests / 可运行测试**：隔离环境下 10 项契约测试通过、52/52 合成 JSON fixture 校验通过，可本地复现。
- **Reproducibility / 可复现**：明确区分特定条件下的研究复现记录与生产农艺结论，不夸大科学有效性。

## Screenshots & live demo / 界面与在线演示

> This is a **de-identified source snapshot**. It intentionally contains no screenshots with real business/user data, and none are fabricated here. The architecture is illustrated by the Mermaid diagram above; use the live entry to see the real product UI.
> 本仓库是**脱敏源码快照**，按合规要求不含含真实业务/用户数据的截图，也不在此伪造演示画面。架构见上方 Mermaid 图，真实界面请通过在线入口查看。

- **Related live platform / 关联在线平台**: https://shhrice.cn/
- **Run locally / 本地运行**: see *Quick start* above; use only the included synthetic samples / 仅使用内置合成样例。

## Contributing / 贡献指南

Contributions and discussions are welcome:

- **Issues**: report a reproducible bug, ask a question, or propose an improvement. Please do **not** paste real credentials, personal data, or restricted research assets. / 提交可复现的问题、提问或改进建议；请勿粘贴真实凭据、个人信息或受限科研资产。
- **Forks**: fork freely for learning, adaptation, or experiments. This is the most welcome form of reuse. / 欢迎自由 Fork 用于学习、改造与实验。
- **Pull requests**: small, focused fixes to this snapshot are welcome. Keep changes consistent with the de-identified scope. / 欢迎针对本快照的小型、聚焦修复，保持脱敏范围一致。
- Related original research repositories remain **private** with full history; they are not part of this snapshot. / 原始科研仓保持完整历史与私有状态，不在本快照范围内。

## Support this project / 支持项目

If this project helps you, please **⭐ Star** the repo and consider forking it for your own experiments. Stars and issues are the main signal that keeps this project maintained — no fake engagement is used or requested. / 如果本项目对你有帮助，欢迎 **⭐ Star** 并 Fork 用于自己的实践；Star 与 Issue 是维持项目维护的主要信号，本项目不使用也不要求任何虚假互动。

## License / 许可

No open-source license is granted for this snapshot. Source is published as a portfolio showcase; research/third-party rights must be confirmed by the author. See *About this snapshot*.
中文：本快照未授予开源许可证，仅用于作品集展示；再使用需作者许可，第三方/科研成果权属由作者自行确认。

---

*Bilingual README · Maintained by [@faymjan](https://github.com/faymjan) · Star ⭐ if useful*
