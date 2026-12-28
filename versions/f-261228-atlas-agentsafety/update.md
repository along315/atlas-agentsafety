# f-261228-atlas-agentsafety · 智能体安全审计

把请求、工具授权、执行和审批串成可追溯的审计记录。按追踪号查看分片输出为何被拦截，或查明哪次授权改变了订单状态。

## 首次部署

使用 [Compose 脚本](../../docs/QUICKSTART.md) 时空库可自动建表。需要分离建表权限的正式环境可先由数据库管理员准备独立 PostgreSQL 17、vector 扩展和应用角色。再由目标表所有者在空库执行下列 SQL 文件。命令通过本机 libpq 的 PGHOST、PGDATABASE、PGUSER 和受限凭据文件选择目标。

```bash
psql -X -v ON_ERROR_STOP=1 -f versions/f-261228-atlas-agentsafety/ddl.sql
python -m app.schema_check
```

运行检查前将 `DATABASE_URL` 设置为同一数据库的 SQLAlchemy 连接地址。核对成功后设置 `ATLAS_BOOTSTRAP_SCHEMA=0`。SQL 文件与自动建表二选一。脚本以事务执行，遇到已存在的表会停止，不能用于覆盖旧库。应用首次启动时第三方组件可另行维护自身的检查点结构。

## 业务初始化与升级

先由管理员在 /api/admin/products 建立商品和两种可见范围的说明。需要演练审批时再向 /api/admin/simulated-orders 登记模拟订单。开启 SAFETY_DUAL_CONTROL=1 后用第二个审批身份做复核。

本次为首个独立版本，没有生产数据回填。测试样本通过 `app.bootstrap --seed` 在受控空库中生成。真实账号和口令不随脚本分发。保留原版本与业务卷，升级前运行备份并在新卷恢复验证。发生不兼容时停止写入，在隔离恢复实例上核对账号、店铺、角色、文件和未完成任务，确认后再切换流量。

[接口结构](../../docs/API.md) · [实测与限制](../../docs/VERIFICATION.md)
