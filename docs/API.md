# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，整数 limit 和 offset 限制范围，可选追踪串筛选；返回字典，越权或参数无效抛 HTTPException |
| GET | `/ready` | 接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常 |
| GET | `/api/admin/readiness` | 按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException |
| GET | `/api/cards/{request_id}` | 以 str 请求号、Actor 和 Session 读取本人历史卡片，返回 dict，归属不符抛 HTTPException |
| POST | `/api/tools/invoke` | 接收 Tool、Response、Actor 与 Session，返回工具结果 dict，校验失败抛 HTTPException |
| POST | `/api/mcp` | 处理 Rpc、Response、Actor、Session 的 MCP 工具消息，返回 JSON-RPC dict，身份或业务拒绝抛 HTTPException |
| GET | `/api/orders` | 查询 Actor 店铺的 Session 内订单，返回 dict 列表，越权抛 HTTPException |
| POST | `/api/orders/{order_id}/cancel` | 以 str 订单号、Cancel 版本、Actor 和 Session 取消订单，返回 dict，条件不符抛 HTTPException |
| GET | `/api/approvals` | 按 Actor 店铺从 Session 取最近申请，返回 dict，越权抛 HTTPException |
| POST | `/api/approvals/{approval_id}/decision` | 由 Actor、Response 和 Session 对 str 审批号执行 Decision，返回 dict，过期或冲突抛 HTTPException |
| POST | `/api/admin/products` | 用 Registration、Actor 和 Session 登记店铺商品，返回 dict，重复、越权或资料含敏感字段抛 HTTPException |
| POST | `/api/admin/simulated-orders` | 用 Simulation、Actor 和 Session 创建本地模拟订单，返回 dict，商品无效或重复键冲突抛 HTTPException |
| GET | `/api/business` | 返回 Actor 所在店铺的业务模式 dict，仅披露渠道代号，无业务异常 |
| POST | `/api/business/orders/sync` | 按 OrderArgs、Actor 和 Session 读取真实订单并落库，返回 dict，归属或来源异常抛 HTTPException |
| GET | `/api/business/operations` | 用 Actor、Session、int 偏移与上限分页查询本渠道操作，返回 dict，权限不符抛 HTTPException |
| POST | `/api/business/operations/{operation_id}/reconcile` | 用 str 操作号、Response、Actor 和 Session 只读核对渠道，返回操作 dict，归属或权限错误抛 HTTPException |
| GET | `/api/business/operations/{operation_id}/history` | 以 str 操作号、Actor 和 Session 读取脱敏状态沿革，返回 dict，跨店或无权限抛 HTTPException |
| GET | `/api/business/operations/{operation_id}/evidence` | 依据 str 操作号、Actor 与 Session 受权调阅渠道核对字段，返回 dict，越权、缺失或配置异常抛 HTTPException |
| POST | `/api/sandbox` | 使用 Task、Actor、Session 执行或恢复任务，返回结果或转人工 dict，参数、权限和预算错误抛 HTTPException |
| GET | `/api/policy` | 根据 Actor 和 Session 返回当前策略 dict，数据库故障抛 SQLAlchemyError |
| PUT | `/api/policy` | 接收 Limits、Actor、Session 发布新版本，返回策略 dict，回归失败或版本冲突抛 HTTPException |
| GET | `/api/policy/history` | 根据 Actor 和 Session 返回最近版本与发布者 dict，无权限抛 HTTPException |
| POST | `/api/check` | 检查 Check 与 Actor 身份，在 Session 记账并向 Response 写追踪头，返回 dict，超限抛 HTTPException |
| POST | `/api/stream` | 对 Chunks 检查后按 Request 协商输出，Actor 与 Session 用于审计，返回 dict 或 SSE，过长抛 HTTPException |
| POST | `/api/context` | 用 Context、Actor 和 Session 分区构造模型输入，返回 dict，越权、预算或上游错误抛 HTTPException |
| GET | `/api/events` | 按 Actor、Session、int 分页、可选 str 风险和双向编号及 bool 结果查询，返回 dict，参数非法抛校验异常 |
| GET | `/api/alerts` | 按 Actor 店铺和 Session 查询去重告警，返回 dict，权限不足抛 HTTPException |
| GET | `/api/runs/{trace_id}` | 以 str 追踪号、Actor 和 Session 查询自己的实际预算，返回 dict，未找到抛 HTTPException |
| GET | `/api/handoffs` | 按 Actor 和 Session 读取本店人工处理队列，返回 dict，权限不足抛 HTTPException |
| POST | `/api/handoffs/{ticket_id}/resolve` | 按 str 工单号、Actor 和 Session 条件结单，返回 dict，资源不可处理抛 HTTPException |
| GET | `/api/regressions` | 按 Actor 和 Session 查询本店最近回归快照，返回 dict，权限不足抛 HTTPException |
| POST | `/api/regressions` | 以 Actor 和 Session 保存一次真实回归，返回 dict，权限或数据库错误向上传递 |
| GET | `/api/audit/backlog` | 按 Actor 和 Session 汇总当前店铺的未投递数量及最早积压时间，返回 dict，越权抛 HTTPException |
| POST | `/api/stream/live` | 从 Request 接收 UTF-8 字节流，可选 str 跟踪号与 Actor，返回 SSE，过长、超时或格式错误抛 HTTPException |
