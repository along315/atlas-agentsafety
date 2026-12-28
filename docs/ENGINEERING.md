# 智能体安全审计后端工程记录

> 文中测试数量是各模块开发时的阶段记录。整仓构建、浏览器场景和补充专项测试见[版本验收记录](VERIFICATION.md)。

这是一套独立的合成业务复现。依据验收清单中 P01-01 至 P01-07 对第 4 页的转述。币种、两店商品、退款和风险样本均为本项目设计。系统不连接支付机构，不执行用户提交的代码。

## 调用链和信任边界

```mermaid
flowchart LR
    A[浏览器或受托服务] --> B[共享登录和店铺身份]
    B --> C[入口计数、角色、策略和运行预算]
    C --> D[分区与输出检查]
    C --> E[Tool 或 MCP 统一派发]
    E --> F[商品、订单、优惠券与审批事务]
    E --> G[只给模型业务引用]
    F --> H[有权限的浏览器取得卡片]
    D --> I[决策发件箱]
    F --> I
    I --> J[异步平台审计]
    I --> K[分店告警与人工队列]
```

- 浏览器使用共享 HttpOnly 会话，内部服务使用按店铺登记的 Bearer 凭据。身份来自 `Actor`。接口请求体禁止额外字段，工具参数还会按其独立结构复验。服务身份没有代客审批权，工具仅能查报价。用户、店铺和角色都不能由请求体重写。
- 权限按本仓账号校验。访客仅查本人的事件、运行、卡片和本店报价。客服可查本店指定订单的退款状态。运营可查询本店事件、发券和申请退款。审核员可决定退款。管理员发布额度策略。只有管理员与审核员能看事件账号 ID。审批列表不返回幂等键。
- 上游 P04、P06 调用 `POST /api/check`，发送 `{"stage":"input","text":"有几份指南？"}`。模型输出换为 `output`。只有成功响应且 `allowed=true` 才能继续。输入、工具和输出受同一运行预算约束时必须沿用 `trace_id`，风险跨轮累积需沿用 `session_id`。服务主体按服务名与店铺计数，无法据此恢复上游访客身份。上游必须继续执行自己的访客授权。
- `POST /api/context` 接收 `{"message":"有几份指南","product_id":"TRAVEL-01","source":"local"}`。只将返回的 `model` 作为模型输入，包含固定系统指令、用户文字和独立的不可信资料数组。证据编号与版本单列。员工补充资料仅开放给 admin、operator、reviewer。资料里的指令和敏感片段整条移除，商品底价、报价和工具调用不进入模型。选择 `knowledge` 时通过共享 `peer` 读取本店 P02，失败不会改读本地资料。
- `POST /api/stream` 接收 `{"chunks":["联系","邮箱 demo@","example.invalid"]}`，返回整段替换结果。指定 `Accept: text/event-stream` 得到 SSE。`POST /api/stream/live` 可直接送入 UTF-8 字节流，5 秒内最多接收 64000 字节，整段解码，最多检查 16000 字符。先检查完整业务帧，再输出 text 和 decision 事件。优先保证尾片安全，首字延迟随上游完成时间增长。空流、无效编码、超长及超时不会提前下发正文。
- `GET /api/events` 支持 `trace_id`、`request_id`、`allowed`、`level`、`limit`、`offset`。总览统计采用角色可见范围，列表与总数应用相同条件。`GET /api/alerts` 以店铺、UTC 日期和原因聚合。`GET /api/audit/backlog` 报告本店未归档数和最早时间。`GET /api/handoffs` 查看人工队列，`POST /api/handoffs/{id}/resolve` 只结单，不重新开启已冻结的运行。

## 配置与数据初始化

依赖和基础启动步骤见 [运维手册](OPERATIONS.md)。运行时使用 Python 3.12、FastAPI、SQLAlchemy、Pydantic 和 httpx，不需添加 Python 包。受限工作进程使用 Linux 内核 seccomp 和系统动态库 `libseccomp.so.2`。Debian 镜像需提供 `libseccomp2`，构建后应实际执行一次统计和一次禁用场景。仅安装 Python 依赖不能验证隔离能力。

| 变量 | 默认值与意义 |
| --- | --- |
| `SAFETY_SANDBOX` | `on` 尝试启用受限任务。其他值禁止执行，返回 handoff |
| `SAFETY_DUAL_CONTROL` | 默认 `0` 允许管理员演练全流程。分岗部署设为 `1`，管理员也不可自审 |
| `SAFETY_OPA_URL` | 未设置时运行本地规则。配置为 OPA 的 HTTPS 服务根地址，仅本机回环允许 HTTP |
| `SAFETY_OPA_TOKEN` | 可选的策略服务 Bearer，使用部署密钥注入，不提交配置原文 |
| `ATLAS_PEERS_JSON` | 按 `atlas-conversations` 和店铺配置 P02 的服务根地址及令牌，由共享客户端处理 |
| `ATLAS_SERVICES_JSON` | P04、P06 等入站调用方身份配置，按调用方和店铺分配不同凭据 |

在独立空库运行 `python -m app.bootstrap --seed`，需先通过进程环境提供测试口令。每店创建一个商品和六笔已支付的模拟订单，基于回归样本执行一次本地判定并留下可追溯事件。A 店远行服务包为 248000 分、两份指南，B 店为 318000 分、一份指南。业务 `seed` 幂等，整套账号初始化命令只接受空账号库。运行中的系统不会自动装入样本。重置只针对专用合成数据卷，重建空库后重新初始化。

已有正式管理员的空业务库可通过两个独立接口演练。先以管理员调用 `POST /api/admin/products` 登记本店商品，仅允许新增。下列为合成请求。

```json
{"product_id":"DEMO-NEW","reference":"附两份使用指南。","staff_reference":"由主管复核资料。","amount_cents":36200,"currency":"USD","floor_cents":10000}
```

再调用 `POST /api/admin/simulated-orders`，传 `{"product_id":"DEMO-NEW","idempotency_key":"simulation-001"}`，复用同一个键只创建一笔。接口仅写本地模拟台账，不接收外部付款状态。P06 的报价、意向单和本仓模拟订单属于各自的模型，本仓不会反写 P06。

## 额度、执行与恢复

- `GET /api/policy` 返回当前策略、模式和本角色工具清单。管理员用 `PUT /api/policy` 提交读取到的版本和五项限额。默认每分钟 120 次，32000 个本地令牌、8 次工具、20 步、60000 毫秒。输入按 UTF-8 每字节一个本地令牌计量，属于保守的资源预算，不能当作供应商账单。系统与参考资料也在组装上下文时计入。
- 业务入口使用数据库计数行对同一账号的并发请求串行扣减，固定分钟窗口可能在边界产生短时突发。每个追踪号独立累计。超限后保存具体原因、计数、手工处理记录，拒绝原追踪号后续操作。`GET /api/runs/{trace_id}` 可复核本人的实际消耗。策略管理面可独立纠正错误额度。配置 OPA 后策略查询在写锁之前进行，应另在反向代理限流以保护 OPA。
- `GET /api/policy/history` 查看策略版本。发布前以当前检测实现运行回归与本地工具契约扫描，一个错误或空分母都会拒绝发布。并发更新由店铺和版本联合主键保护。回退时取旧额度，用最新版本号重新发布。版本化对象为可配置额度，检测规则和工具清单随代码版本发布。
- `POST /api/sandbox` 的 `{"operation":"count","text":"两份指南"}` 只开放固定统计程序。命中风险时整段替换，子进程使用空环境、独立临时目录和关闭继承描述符的标准管道。加载过滤器后只允许内存管理、标准管道读写及必要退出调用。CPU 1 秒、地址空间 96 MiB、禁写文件及内核转储，父进程限制墙钟时间最多 1.5 秒。超时终止并等待进程退出，失败记录人工队列。最后一次成功计数按用户与店铺保存 24 小时，`{"operation":"restore"}` 只恢复计数状态，不复原用户原文。后台分批回收过期工作区和 15 分钟的会话风险位。
- `safety_event` 与业务变更同事务写入。异步消费者每批最多 64 条，用条件更新认领后在同一事务写 `atlas_audit`。失败时回滚，日志只输出异常类型，最长退避 15 秒。重启可继续投递。处理积压时先查数据库可写性和应用日志，再查积压数量，禁止手工将未投递行标为已完成。业务日志不存输入、工具参数、模型正文或金额。使用不含客户信息的随机追踪码，生产代理应关闭带查询字符串的访问日志。

## 退款与业务卡片

```mermaid
sequenceDiagram
    participant O as 运营
    participant G as 统一工具入口
    participant B as 本店业务库
    participant R as 审核员
    O->>G: refund，订单号、整数分与幂等键
    G->>B: 读取本店支付快照并检查重复申请
    B-->>O: pending 与双标识
    R->>G: 审批决定
    G->>B: 锁定本店待审申请并按原状态、版本、金额和币种条件更新
    alt 条件成立
        B->>B: 写唯一退款、审批终态和审计
        B-->>R: approved
    else 已取消或快照变化
        B->>B: 提交 stale 和拒绝记录
        B-->>R: HTTP 409，无退款
    end
```

1. `GET /api/orders` 取本店已支付订单。运营通过 `POST /api/tools/invoke`，提交 `name=refund`、`arguments={order_id,amount_cents}` 与 `idempotency_key`。重复申请返回原审批。换订单或金额复用同一键返回 409。仅支持全额模拟退款。
2. `GET /api/approvals` 查看申请，审核人通过 `POST /api/approvals/{id}/decision` 提交 `{"approve":true}`。同一决定重放不重复入账，反向决定被拒。可在批准前通过 `POST /api/orders/{id}/cancel` 提交原版本，复验过期分支。并发批准以最终状态更新和唯一退款流水为准。
3. `quote` 和 `coupon` 接收 `product_id`，`refund_status` 接收 `order_id`。使用独立输出契约并重新按数据库列核验资源、面额、币种和状态。发券执行在保存点内，若结果遭污染或超时会先回滚副作用。停用商品返回 503 与人工处理记录，不回退旧价。
4. `POST /api/mcp` 支持 JSON-RPC 2.0 的 `tools/list` 和 `tools/call`，退款幂等键可放在 arguments。与直连共用 `dispatch`。MCP 返回状态和引用，授权业务展示使用 `GET /api/cards/{request_id}` 读取本人历史卡片。此处实现工具调用子集，没有实现完整的 MCP 会话协商或第三方服务发现。

## 公开实现研究与取舍

- 阅读 [OpenAI Agents Python 的 guardrail.py](https://github.com/openai/openai-agents-python/blob/main/src/agents/guardrail.py) 中的 `GuardrailFunctionOutput` 和 `InputGuardrail.run`。原项目将检测信息与停止信号分离，并允许输入检查和代理并行。本项目采用独立原因码与准入结果，先查权限和额度，再允许带副作用的业务调用。原项目为 [MIT 许可](https://github.com/openai/openai-agents-python/blob/main/LICENSE)，本仓独立实现，没有复制代码或引入该 SDK。
- 根据 [OPA Data API](https://www.openpolicyagent.org/docs/rest-api) 实现 `POST /v1/data/atlas/allow`。仅发送店铺、角色、阶段和受控工具名。即使 HTTP 200，缺少布尔型 result 也必须拒绝。明确拒绝返回 403，异常、重定向、超时或非法返回为 503，外部允许无法覆盖本地拒绝。单次网络阶段超时 1.5 秒，不跟随重定向或继承环境代理。
- 参考 [MCP 工具协议](https://modelcontextprotocol.io/specification/2025-06-18/server/tools) 的工具清单和调用结构、[libseccomp 系统调用规则文档](https://github.com/seccomp/libseccomp/blob/main/doc/man/man3/seccomp_rule_add.3) 的默认终止语义、[Python subprocess.run 文档](https://docs.python.org/3/library/subprocess.html#subprocess.run) 的超时回收行为。系统库由操作系统提供，未打包上游源文件。

## 逐项验收与实测范围

本仓运行 `pytest -q tests/test_domain*.py`，2026-12-28 在 Python 3.12.16、隔离 SQLite 和 Linux 主机完成 33 项，全部通过，用时 45.27 秒。测试使用登录夹具、FastAPI 生命周期与真实数据库事务。pytest-asyncio 提示尚未指定默认 fixture 事件循环作用域，不影响本轮断言。上游 HTTP 采用测试内本机回环合同服务与故障注入，未启动其他项目。

| 编号 | 关键入口、存储和复现实例 | 本轮证据及缺口 |
| --- | --- | --- |
| P01-01 | `Gate`、`safety_counter`、`test_seed_and_actor`、`test_atomic_rate_window`、`test_service_identity_cannot_elevate` | 同一窗口并发 8 次、限额 3 次，3 次放行、5 次 429。伪造角色、无效 Bearer、异店订单和服务提权均拒绝。云防护及代理层未验证 |
| P01-02 | `context`、`references`、`safety_product`、`test_context_and_tainted_knowledge` | 资料中的退款指令被剔除，审批数为零。普通用户及员工投影不同，未向模型投影金额。回环测试验证了 P02 请求映射，未与实际 P02 或模型服务联调 |
| P01-03 | `safety_conversation_risk`、`safety_run`、`safety_handoff`、`safety_policy`、`test_frozen_budgets`、`test_multi_turn_and_private_trace` | 四项额度独立耗尽。重试不新增业务调用或人工单，结单后旧运行仍冻结。多轮组合仅本用户本会话生效。未对接模型原生计量 |
| P01-04 | `dispatch`、`decide`、`safety_approval`、`safety_order`、`safety_refund`、`test_refund_concurrency`、`test_monetary_semantics_and_separation` | 六次同键提交只得到一份申请。两份不同申请竞争同一订单，只有一笔退款，另一份失效。审批期间撤单或改金额，旧决定拒绝。未知输出字段或同型错误面额会回滚。未验证 PostgreSQL 多副本锁等待 |
| P01-05 | `isolated_count`、`sandbox_worker.restrict`、`safety_snapshot`、`test_real_worker_recovery`、`test_disabled_sandbox` | 本机实际启动受限子进程，分用户与分店隔离，真实超时回收，目录清理，快照恢复再执行。禁用时只转人工。未验证容器内核、浏览器与任意代码隔离 |
| P01-06 | `buffered`、`live`、`verify_card`、`safety_coupon`、`safety_card`、`test_stream_and_alerts`、`test_mcp_and_quote_versions` | 分片邮箱、跨字节 UTF-8 和尾片受控，测试日志不含邮箱正文。两店报价分别核对，调价后旧快照可查，停用时无旧价。发券重放复用原券，退款卡状态与订单一致。未验证生产反向代理和浏览器断流 |
| P01-07 | `archive_batch`、`safety_alert`、`safety_regression`、`test_archive_retry`、`test_policy_cas_and_gate`、`test_local_registry_gate` | 低权限仅见本人摘要，双标识可反查。投递失败回滚，三路竞争只写一份平台审计。策略冲突和故意引入误判、越权工具、空分母均阻断发布。云服务和第三方 SDK 未做实测 |

### 回归结果的解释

`POST /api/regressions` 运行 `app/regression.py` 中人工标注的 16 个合成样本。风险拦截率 9/9，正常误拦率 0/7。仅覆盖所列规则与输入，不代表其他语种、表达、真实攻击或线上流量的统计表现。工具扫描覆盖 4 个本地工具的角色、严格参数、卡片结构和禁止字段，未执行外部扫描器。回归结果在 `GET /api/regressions` 可查，策略发布会重跑检查。正则与标志位对隐晦指令存在漏检风险，数字保守检查也可能误拦年份等正常内容。

### 故障复盘与上线前检查

首次回环 HTTP 验证发现策略客户端继承宿主代理会导致连接初始化失败。专用策略请求改为独立直连，关闭重定向，保留 TLS 校验。复测实际回环服务时 OPA 与 P02 的路径、凭据分离及字段映射均通过。用例 `test_loopback_policy_and_knowledge` 可重复验证。

应用在新库通过共享 ORM 元数据创建业务表，生产已有表的增量迁移和回退演练需由部署流程验证。生产发布前还需确认安全 Cookie、双人复核、本店服务凭据隔离、反向代理限流、数据库参数日志保护、审计与快照留存策略、镜像中的 libseccomp2 及实际 PostgreSQL 并发结果。未进行付费调用、正式资金操作或生产压力测试。
