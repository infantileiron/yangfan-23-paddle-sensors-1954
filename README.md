# 栎湾桨造·独木舟划桨挠度台架换线

用整批重采样和独立试制批的误差证据，制定划桨质检台的通道采集清单。

栎湾桨造装配与质检组 · 11 人，负责三款独木舟划桨的新桨定挠度试验。班组每次试制改用相同的 160 N 载荷压桨，逐支扫描六个候选通道，另用基准激光测量记录加载端挠度。换线前由台架员手工比较试制批数据，确定下一班的采集路线。

- 同一试制批内多支桨共享胶合、压模和含水条件，逐支随机拆分会高估泛化。
- 不同通道采集耗时不等，只挑相关系数最高的通道无法落实班组节拍。
- 精简通道可能对全体均值影响很小，却集中拖低某个试制批的挠度预测。

**上游** 读取 RIG-04 固定载荷试验的批号、六个候选通道和激光基准挠度。

**下游** 向台架维护班交接保留通道、可停采通道、误差门禁和完整签发状态。

## 业务接口

| 模块 | 接口 |
|---|---|
| 挠度测次批 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV |
| 通道精简复核 | `POST /api/runs` 提交异步计算，`GET /api/runs/{id}` 读取状态、结果和指标 |
| 采集通道决策 | `GET /api/domain/rig-refit/{run_id}` 提供下游结构化数据，`GET /api/runs/{id}/csv` 导出明细 |
| 台架换线单 | `POST /api/runs/{id}/review` 复核签发，`GET /api/runs/{id}/handoff.csv` 导出已签发项目 |
| 激光挠度更正 | `POST /api/corrections` 按测次号补交挠度更正，`GET /api/corrections` 查询受理记录 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回、更正记录 |

## 激光尺复标后的挠度更正

激光尺复标后，台架员按测次号向原计算单补交挠度更正，系统按版本链管理重验：

1. **整份退回**：更正锚定 `run_id` 所属数据批；任一测次号不属于原批，整份更正 422 退回，不落地、不产生计算单。
2. **按影响范围选重验路径**：更正只涉及盲测批时，沿用对应建模版本确定的候选通道组合（`mode=revalidation`），用新数据重新做 Ridge 盲测，不重新选通道；更正涉及建模批时，重新执行稳定性选择、通道枚举与完整拟合（`mode=full`）。
3. **旧结论回读**：每次受理生成更正后的数据版本和新版本计算单（同一 `lineage_id` 下 `lineage_version` 递增），旧计算单、旧复核签发与交接 CSV 全部保留可读。
4. **暂停签发**：更正受理起，该版本链上的计算单暂停签发，其他版本链照常；接口返回「更正重验中，暂停签发」。
5. **并发受理**：重算未完成也能继续收更正，每份受理都挂一个新版本；结果乱序返回时只认 `is_current=true` 的最新一版，旧版本永久不可再签发。
6. **恢复签发**：最新版本重验成功并通过现行误差线（越线则出「维持全采」单，仍属成功终态）后恢复签审；最新版本停在失败态时整条链保持暂停。
7. **重试幂等**：同一份更正（相同测次号与挠度值的哈希）重复提交不新增计算单；若既有重验单已失败，重试会把原单重新入队（`outcome=requeued`），成功重试返回 `existing`。

## 模型与输入

**按试制批 Bootstrap 的 Lasso 稳定性选择与 Ridge 盲测**

进行 80 轮有放回的建模批号抽样，整批拼接后标准化通道和目标，固定 L1 惩罚 0.14 拟合。以非零系数出现频次为稳定度，从频率至少 75% 的通道中枚举预算内组合，优先最大化稳定度之和，再比较绝对系数之和、采集耗时和端口号。分别用全通道和候选通道在建模组拟合标准化 Ridge，于独立整批盲测比较总体和单批 MAE。候选总体 MAE 上限 0.40 mm、最差单批上限 0.55 mm，较全通道的误差增量上限分别为 0.20 mm 和 0.35 mm，任一越线则维持全采。固定随机种子 230429，输入行按测次号排序。通道预算只能选择整数秒，输入不足、批号泄漏或无稳定通道时拒绝出单。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 测次编号 | text |
| `lot` | 试制批号 | text |
| `split` | 数据分组 | 建模 / 盲测 |
| `root_strain` | 桨柄根部应变（με） | 0–4000 |
| `neck_travel` | 过渡颈位移（mm） | 0–10 |
| `tip_accel` | 桨尖振动峰值（g） | 0–25 |
| `clamp_pressure` | 夹具气压（kPa） | 0–400 |
| `shop_temp` | 试验间温度（°C） | 5–45 |
| `return_current` | 回程电流（A） | 0–15 |
| `laser_flex` | 激光基准挠度（mm） | 0–40 |

运行参数 `scan_budget` 默认 20，范围 5–46。按端口计时，保留的候选通道耗时之和须落在预算内。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19502/healthz
```

API `http://127.0.0.1:19502`，OpenAPI 入口 `/docs`，数据库端口 `18002`（loopback）。
网关、FastAPI、计算 worker、PostgreSQL 16、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 观察员 `viewer` | 读取数据、计算、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19502/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

补交激光挠度更正（`laser_flex` 量程 0–40 mm，测次号须全部属于该计算单原批）：

```bash
curl -fsS http://127.0.0.1:19502/api/corrections \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"run_id":"<原计算单 id>","items":[{"sample_id":"LW-13-01","laser_flex":12.34}],
       "note":"激光尺复标后补交挠度更正"}'
```

## 演示班次

种子数据 `栎湾_RIG04_160N_换线评估_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 08:10 台架员导出栎湾_RIG04_160N_换线评估_2026-11-29.csv。
2. 08:25 核对 LW-01 至 LW-12 为建模批，共 120 条，LW-13 至 LW-16 为盲测批，共 40 条。
3. 08:40 以每支 20 秒采集预算提交通道精简计算。
4. 08:45 检查 A1 与 A2 的稳定率和 4 个盲测批的误差增量。
5. 09:05 台架员向复核员交接 A1、A2 保留和其余端口停采意见。
6. 09:20 复核员逐一勾选 A1 至 A6 并签发，下一班按完整换线单更新采集表。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- 测试位于 `backend/tests/`，在 `backend/` 下执行 `python -m pytest`；测试使用临时 SQLite 与桩 Redis，不依赖外部服务，覆盖更正受理、版本链、暂停/恢复签发、幂等重试与旧单回读。
- `backend/src/business` 存放数据生成、核心算法和业务交接，`models/routes/services` 管理存储、认证、任务和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
