# 智能体安全审计

把请求、工具授权、执行和审批串成可追溯的审计记录。按追踪号查看分片输出为何被拦截，或查明哪次授权改变了订单状态。

[查看实机操作视频 · 27.0 秒](docs/media/walkthrough.mp4)　[五轮复审与复验](docs/RELEASE.md)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![智能体安全审计的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。公开仓库可以直接克隆。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-agentsafety.git
cd atlas-agentsafety
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8611/health
```

打开 [本机工作台](http://127.0.0.1:8611/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

## 首次检查一条顾客提问

1. 用本店管理员登录「安全检测」，选择「用户输入」，将待检测文本替换为“植物园通行证（GARDEN-PASS）如何激活？”，点击「执行检测」。单次文本检查无需先登记商品。
2. 在「服务端判定」看放行结果、原因及策略版本，点击「查看事件」。记下请求编号，改用同一追踪编号检索，核对刚才的事件属于这次检测。
3. 切换「流式输出」，按两行输入“内部底”和“价信息”，执行后查看安全输出和审计原因，确认没有把敏感原文发给顾客。这里验证的是本地策略，默认文字 CLI 不提供云端风控或交易授权。
4. 若还要处理订单，先核对业务模式。只有模拟模式可在「退款审批」登记模拟商品和订单，模拟金额使用 USD。正式通道需按店配置 `SAFETY_BUSINESS_JSON` 对接可信业务服务，并由另一名审核员复核。回执未确认时先对账，不重复发起退款。

## 正式退款与发券

旧版只能操作演练账本。现在按店铺绑定可信渠道，发起人和审批人分开。余额与订单以渠道为准，超时保存未确认操作并独立查回执。

本机没有商户授权。启用前须用供应商提供的验收账户验证签收、撤单、退款、发券和对账。

[业务复核](docs/BUSINESS_REVIEW.md) · [页面复核](docs/FRONTEND_REVIEW.md) · [部署与账号](docs/DEPLOYMENT_REVIEW.md) · [升级和回退](docs/UPGRADE.md) · [就绪检查](docs/READINESS.md)

下图来自本机 HTTPS 配置，使用独立空库创建管理员后登录。没有导入演练数据。部署时先用 `/health` 确认进程存活，再检查 `/ready` 和管理员接口 `/api/admin/readiness`。上游凭据及模型效果另行验收。

![智能体安全审计首次登录](docs/media/production.png)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。

1. 在「审计事件」查看风险分布和决策链，进入「安全检测」并选择「流式输出」。
2. 把合成句子中的“底”和“价”分在相邻两行，执行检测，检查拦截原因和替代输出。
3. 点击「查看事件」，通过请求编号定位本次判定，点击「查看同一追踪」核对关联记录。
4. 进入「安全回归」并运行，分别查看风险样本拦截率和正常样本误拦率，逐例核对实际结果。

演示仅新增检测与回归记录，不修改订单或防护策略。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![智能体安全审计的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | Linux libseccomp2、独立受限子进程、流式响应 |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["输入审查与分片缓冲"] --> B["角色及资源授权"] --> C["执行、审批与事件追踪"]
    B --> D["本店业务记录与审计"]
```

策略命中、订单归属、金额和最终写入由业务代码核验。文本模型不能签发审批。可通过 SAFETY_OPA_URL 接入外部策略服务。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/verify-release.sh fresh` | 用正式配置从版本 SQL 建立独立空库，检查两店权限、会话与本仓业务 |
| `./scripts/verify-release.sh upgrade` | 通过 Git 历史恢复上版结构，带数据升级并执行相同检查 |
| `./scripts/atlas.sh account create editor shop-a operator 运营` | 交互创建独立岗位账号 |
| `./scripts/atlas.sh account revoke editor shop-a operator` | 撤销该账号已有会话 |
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

隔离执行器只接收受限的文本任务。正式交易须配置并验证商户接口，未实际划款。生产还需验证外部策略、高并发审计积压、人工值守与留存策略。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-agentsafety/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[对话数据工坊](https://github.com/along315/atlas-conversations)
- 实现参考　[openai-agents-python](https://github.com/openai/openai-agents-python) · [libseccomp](https://github.com/seccomp/libseccomp)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
