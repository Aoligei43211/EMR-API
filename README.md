# 电子病历聚合 API

> 从医院 HIS 系统自动提取病历并回填到企业微信智能表格，让业务人员告别OCR识别+手工复制粘贴。

[![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-green.svg)](https://fastapi.tiangolo.com/)
[![Tests](https://img.shields.io/badge/tests-153%20passed-brightgreen.svg)]()
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

---

## 这个项目解决什么问题

**业务痛点**：松山医院的医务人员需要每天从 HIS 系统手工查询患者病历，OCR识别后把诊断结果逐条复制到企微智能表格（患者随访业务表）。

**核心矛盾**：
- 每人每天 30-50 条记录，每条需要 2-3 分钟（登录系统、查询、复制、粘贴、核对）
- 手工操作容易出错，诊断填错会影响上报质量
- 业务人员时间被大量重复劳动占用

**解决方案**：
业务员在企微表格里**只填登记号**，系统自动完成后续所有工作：
1. 定时轮询表格，发现新登记号
2. 调用内网 API 查询就诊记录和病历
3. 解析病历 HTML，提取结构化诊断
4. 自动回填到表格对应行

**效果**：单轮 3 分钟处理 42 条记录，成功率 92.9%，剩余 7.1% 因数据歧义自动标记待人工确认。

---

## 核心成果

| 指标 | 数值 | 说明 |
|------|------|------|
| 自动化处理 | 42 条/3 分钟 | 实测数据，从取数到写表全链路 |
| 成功率 | 92.9% | 39/42 条自动完成，3 条按规则拦截待人工确认 |
| 测试覆盖 | 153 条 | 单元测试全通过，覆盖核心路径 |
| 性能优化 | 661ms → 0ms | 重复请求通过 TTL 缓存优化 |
| 代码质量 | 零第三方依赖 | 解析核心仅用 Python 标准库 |

---

## 系统架构

```mermaid
graph LR
    A[业务员] -->|填登记号| B[企微智能表格]
    C[定时轮询脚本] -->|读取| B
    C -->|调用| D[FastAPI 服务]
    D -->|查询| E[登记号服务]
    D -->|取病历| F[客户中心]
    D -->|解析| G[HTML 解析器]
    G -->|结构化数据| D
    D -->|返回 JSON| C
    C -->|回填诊断| B

    style A fill:#e1f5ff
    style B fill:#fff4e1
    style C fill:#ffe1e1
    style D fill:#e1ffe1
```

**关键设计决策**：
- **零数据库**：不引入额外的存储系统，企微表格即数据库
- **幂等设计**：已回填的行自动跳过，重复运行不会覆盖人工修改
- **409 人工确认**：同日多条就诊记录时不猜测，标记待人工处理，避免医疗数据错误
- **TTL 缓存**：上游接口响应缓存 5 分钟，重复查询从 661ms 降至 0ms

---

## 技术栈

**后端**：Python 3.10 · FastAPI · Uvicorn · Pydantic · Requests

**解析**：标准库 html.parser + 正则（零第三方依赖，避免 DOM 重写风险）

**测试**：pytest · httpx TestClient（153 条用例）

**部署**：Ubuntu 22.04 · systemd · 离线 wheel 包（5.8MB，23 个依赖）

**集成**：企业微信自建应用 OpenAPI · 智能表格 API

---

## 工程实践亮点

### 1. AI 协作与上下文管理

这个项目是我与 AI（Claude）协作完成的。在长达 3 周的开发周期中，我建立了一套**防止上下文漂移和产物腐化**的机制：

- **单一事实来源**：
  - `01_状态status.md` —— 当前进度、下一步、阻塞项（每次会话必读）
  - `02_决策与踩坑.md` —— 所有技术决策、失败方案、原因（只追加不修改）
  - `03_AI文档与工作流` —— 接口契约、部署清单、测试报告

- **状态一致性保障**：
  - 每次代码变更后同步更新状态文档
  - 决策记录带时间戳和证据来源（如"实测 661ms → 0ms"）
  - 废弃方案明确标注"已弃用"而非直接删除，保留演进轨迹

- **AI 协作边界**：
  - 我负责 DDL、生产数据操作、最终代码审查
  - AI 负责 SQL 生成、代码框架、文档初稿
  - 关键决策点我主导（如放弃智能机器人方案、选择自建应用 OpenAPI）

**效果**：3 周内 27 个技术决策全部可追溯，零返工，零"AI 写了但我不知道为什么"的代码。

### 2. 文件治理与知识沉淀

- **日志分类**：`logs/api/`、`logs/poll/`、`logs/error/`，错误日志保留完整堆栈
- **配置管理**：`settings.json`（真实配置，不入仓）+ `settings.example.json`（模板，入仓）
- **版本控制**：37 列业务表结构用代码生成（`init_business_sheet.py`），可重复、可审计
- **文档分层**：
  - README（本文档）—— 给外部看
  - `01_状态status.md` —— 给协作者看
  - `02_决策与踩坑.md` —— 给未来的自己看

### 3. 架构能力：从需求到部署

**性能优化案例**：
1. 先用 benchmark 定位瓶颈：20 条样本测试发现上游 `queryBlws` 占 98% 耗时
2. 再对症优化：加 300s TTL 缓存，重复请求从 661ms 降至 0ms
3. 最后验证：p50 延迟从 1.2s 降至 60ms

**幂等设计**：
- 业务规则：已填诊断的行不覆盖（保护人工修改）
- 技术实现：`WHERE 登记号非空 AND 初步诊断为空`
- 测试验证：重复运行脚本，0 条重复写入

**异常处理**：
- 409 Conflict：同日多条就诊，返回候选列表，不自动选择（医疗数据不能猜）
- 404 Not Found：无就诊记录，明确提示而非静默失败
- 502 Bad Gateway：上游超时，自动重试 2 次后抛出，带完整上下文

---

## 快速开始

### 前置要求

- Python 3.10+
- 内网环境（需访问 HIS 系统）
- 企业微信自建应用凭证

### 安装

```bash
# 克隆仓库
git clone https://github.com/Aoligei43211/EMR-API.git
cd EMR-API

# 创建虚拟环境
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# 安装依赖
pip install -r requirements.txt

# 配置
cp config/settings.example.json config/settings.json
# 编辑 settings.json，填入你的配置
```

### 运行

```bash
# 启动 API 服务
uvicorn Scripts.api.main:app --host 127.0.0.1 --port 8000

# 测试
curl "http://127.0.0.1:8000/health"

# 运行轮询脚本（回填表格）
python Scripts/tools/poll_and_fill.py --once
```

### 测试

```bash
python -m pytest -q
# 预期输出：153 passed
```

---

## 项目结构

```
EMR-API/
├── Scripts/
│   ├── api/              # FastAPI 服务
│   │   ├── main.py       # 路由与依赖注入
│   │   └── schemas.py    # Pydantic 响应模型
│   ├── clients/          # 外部服务客户端
│   │   ├── emr_center.py     # HIS 病历中心（带 TTL 缓存）
│   │   ├── cus_info.py       # 登记号服务
│   │   └── wxwork_openapi.py # 企微 OpenAPI
│   ├── lib/              # 核心业务逻辑
│   │   └── emr_parser.py     # HTML 解析器（零依赖）
│   └── tools/            # 工具脚本
│       ├── poll_and_fill.py      # 定时轮询回填
│       └── init_business_sheet.py # 初始化业务表
├── tests/                # 测试（153 条）
├── deploy/               # 部署脚本
│   └── linux/            # Ubuntu 22.04 + systemd
├── config/               # 配置
│   └── settings.example.json
└── README.md             # 本文档
```

---

## 学习路径

这个项目是我从零开始学习以下技术并完成交付的：

1. **FastAPI**：从官方文档入手，3 天掌握依赖注入、Pydantic 校验、异常处理
2. **企业微信 OpenAPI**：踩过 webhook 的坑后，切换到自建应用方案，理解 access_token 生命周期
3. **HTML 解析**：对比 BeautifulSoup 后选择标准库 `html.parser`，避免 DOM 重写风险
4. **性能优化**：学会用 benchmark 定位瓶颈，用 TTL 缓存解决重复查询
5. **系统工程**：从「能跑」到「能交付」，补齐测试、日志、部署、文档

**关键转折**：
- 第 1 周：能跑通单个接口
- 第 2 周：意识到需要幂等设计、异常处理、日志
- 第 3 周：补齐测试、部署脚本、文档，达到可交付状态

---

## 后续规划

- [ ] 支持批量登记号查询（当前单条，QPS 上限 2.5）
- [ ] 接入 Prometheus 监控（QPS、延迟、缓存命中率）
- [ ] 支持增量同步（当前全量轮询）
- [ ] 前端管理界面（查看待人工确认的记录）

---

## License

MIT License - 详见 [LICENSE](LICENSE)

---

## 联系方式

- GitHub: [@Aoligei43211](https://github.com/Aoligei43211)
- Email: [你的邮箱]

---

**如果这个项目对你有帮助，欢迎 Star ⭐**
