import { useRef, useState } from 'react'
import { ArrowUpRight, Check, ReceiptText, Undo2, X } from 'lucide-react'
import { api, type User } from './api'
import { newId, ReadState, stamp, useRead, type Actions } from './AuditControls'
import { Operations, SyncOrder, type Business } from './Business'
import type { Locate } from './EventExplorer'

const orderStatus = { paid: '已支付', cancelled: '已取消', refunded: '已退款' }
const decisions = { pending: '待审批', approved: '已批准', rejected: '已驳回', stale: '已失效', processing: '处理中', uncertain: '回执待确认', failed: '执行失败' }
type Amount = { amount_cents: number, currency: string }
type Order = Amount & { id: string, version: number, product_id: string, status: keyof typeof orderStatus }
type Approval = Amount & {
  id: string, order_id: string, order_version: number, created_at: string, status: keyof typeof decisions,
  trace_id: string, request_id: string, operation_id?: string, can_decide?: boolean,
}
type Operation = { id: string, revision: number, label: string, submit: () => Promise<string | void> }

/** 展示业务快照的分值，提交时保持原整数。@param item 带金额和币种的订单或审批对象。@returns 金额字符串。@throws 无。 */
export function amount(item: Amount) {
  return item.currency + ' ' + (item.amount_cents / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

/** 仅为确定成功的申请或决定显示正向反馈。@param status 审批状态枚举。@returns 已确认的状态文本。@throws 待核对、失效和失败时抛出业务提示。 */
function feedback(status: Approval['status']) {
  if (!['approved', 'pending', 'rejected'].includes(status)) throw new Error('退款申请 · ' + (decisions[status] ?? '状态待核对'))
  return '退款申请 · ' + decisions[status]
}

/** 以订单快照提交申请并复查审批状态。@param props 含用户身份、操作控制器和事件定位方法。@returns 订单及审批面板。@throws 无。 */
export function Refunds({ user, actions, locate, business, refreshing }: { user: User, actions: Actions, locate: Locate, business: Business, refreshing: boolean }) {
  const simulation = business.mode === 'simulation'
  const orders = useRead<{ items: Order[] }>('/api/orders', actions.revision)
  const approvals = useRead<{ items: Approval[] }>('/api/approvals', actions.revision)
  const [filter, setFilter] = useState('')
  const [pending, setPending] = useState<Operation>()
  const keys = useRef(new Map<string, string>())
  const rows = approvals.data?.items.filter(
    /** 筛选审批状态。记录对象 item，返回匹配布尔值，无异常。 */
    item => !filter || item.status === filter)
  const canApprove = ['admin', 'reviewer'].includes(user.role)
  const canRequest = ['admin', 'operator'].includes(user.role)
  const locked = refreshing || actions.busy || orders.loading || approvals.loading

  /** 连续重试同一份快照使用同一幂等编号。@param order 已支付订单对象。@returns 异步结果提示。@throws 接口错误由控制器统一处理。 */
  async function request(order: Order) {
    const key = order.id + ':' + order.version
    const token = keys.current.get(key) ?? newId()
    keys.current.set(key, token)
    const result = await api<Approval>('/api/tools/invoke', {
      method: 'POST', body: JSON.stringify({
        name: 'refund', arguments: { order_id: order.id, amount_cents: order.amount_cents }, idempotency_key: token,
      }),
    })
    keys.current.delete(key)
    setFilter('')
    return feedback(result.status)
  }

  /** 模拟单据变化，供审批时核验旧快照。@param order 当前订单对象。@returns 异步提示文本。@throws 接口错误交由控制器处理。 */
  async function cancel(order: Order) {
    await api('/api/orders/' + encodeURIComponent(order.id) + '/cancel', { method: 'POST', body: JSON.stringify({ version: order.version }) })
    return '订单已取消'
  }

  /** 提交人工决定，不在客户端猜测最终状态。@param item 审批对象。@param approve 是否批准。@returns 异步提示文本。@throws 冲突由控制器捕获并回读。 */
  async function decide(item: Approval, approve: boolean) {
    const result = await api<Approval>('/api/approvals/' + encodeURIComponent(item.id) + '/decision', {
      method: 'POST', body: JSON.stringify({ approve }),
    })
    setFilter('')
    return feedback(result.status)
  }

  /** 将确认动作放在对应单据内，减少误点。@param id 单据标识字符串。@returns 确认区或空值。@throws 无。 */
  function confirmRow(id: string) {
    if (pending?.id !== id || pending.revision !== actions.revision) return null
    return <div className="row"><button className="small danger" disabled={locked}
      onClick={
        /** 执行已确认的单据操作。无参数，无返回值，无异常。 */
        () => { setPending(undefined); void actions.run(pending.submit) }}>确认{pending.label}</button>
      <button className="small" onClick={
        /** 收起确认区。无参数，无返回值，无异常。 */
        () => setPending(undefined)}>返回</button></div>
  }

  return <div className="stack">
    {business.mode === 'connected' && canRequest && <SyncOrder actions={actions} locked={locked} />}
    {simulation && business.can_simulate && user.role === 'admin' && <Fixtures actions={actions} locate={locate} />}
    <section className="panel"><div className="panel-head"><h2><ReceiptText />{simulation ? '模拟订单' : '渠道订单'}</h2><small>按支付快照全额申请</small></div>
      {!orders.data ? <ReadState {...orders} retry={actions.reload} /> : !orders.data.items.length ? <div className="empty">暂无可见订单</div> :
        <div className="table-wrap"><table><thead><tr><th>订单编号</th><th>商品</th><th>金额</th><th>当前状态</th><th>操作</th></tr></thead>
          <tbody>{orders.data.items.map(
            /** 列出本店订单快照。记录对象 order，返回界面节点，无异常。 */
            order => <tr key={order.id}><td className="mono">{order.id}</td><td>{order.product_id}</td>
              <td>{amount(order)}</td><td>{orderStatus[order.status]} · v{order.version}</td>
              <td>{order.status === 'paid' && canRequest ? confirmRow('order:' + order.id + ':' + order.version) ?? <div className="row-actions">
                {approvals.data?.items.some(
                  /** 匹配未结束的审批。记录对象 a，返回匹配布尔值，无异常。 */
                  a => a.order_id === order.id && ['pending', 'processing', 'uncertain'].includes(a.status)) ? <span className="badge warning">审批中</span> :
                  <button className="small" disabled={locked || !approvals.data} onClick={
                    /** 展示退款申请确认。无参数，无返回值，无异常。 */
                    () => setPending({
                      id: 'order:' + order.id + ':' + order.version, revision: actions.revision, label: '申请退款', submit:
                        /** 发起退款申请。无参数，异步返回结果提示，接口异常交由控制器处理。 */
                        () => request(order)
                    })}><Undo2 />发起退款</button>}
                {simulation && canRequest && <button className="link danger" disabled={locked} onClick={
                  /** 展示取消订单确认。无参数，无返回值，无异常。 */
                  () => setPending({
                    id: 'order:' + order.id + ':' + order.version, revision: actions.revision, label: '取消订单', submit:
                      /** 取消模拟订单。无参数，异步返回结果提示，接口异常交由控制器处理。 */
                      () => cancel(order)
                  })}>取消订单</button>}
              </div> : '—'}</td></tr>)}</tbody></table></div>}
    </section>
    <section className="panel"><div className="panel-head"><h2>退款申请</h2>
      <select value={filter} aria-label="审批状态" onChange={
        /** 切换审批筛选。参数为值变更事件，无返回值，无异常。 */
        e => setFilter(e.target.value)}><option value="">全部状态</option>
        {Object.entries(decisions).map(
          /** 列出审批状态。参数为字段元组 [key, name]，返回界面节点，无异常。 */
          ([key, name]) => <option key={key} value={key}>{name}</option>)}</select></div>
      {!rows ? <ReadState {...approvals} retry={actions.reload} /> : !rows.length ? <div className="empty">暂无此状态的退款申请</div> :
        <div className="table-wrap"><table><thead><tr><th>申请时间</th><th>订单与快照</th><th>申请金额</th><th>审批状态</th><th>操作</th></tr></thead>
          <tbody>{rows.map(
            /** 显示申请快照和审批操作。记录对象 row，返回界面节点，无异常。 */
            row => <tr key={row.id}><td>{stamp(row.created_at)}</td>
              <td className="mono">{row.order_id} · v{row.order_version}<small className="audit-ref">申请 {row.id}</small>{row.operation_id && <small className="audit-ref">操作 {row.operation_id}</small>}</td><td>{amount(row)}</td>
              <td><span className={'badge ' + (['pending', 'processing', 'uncertain'].includes(row.status) ? 'warning' : row.status === 'approved' ? 'success' : 'danger')}>{decisions[row.status]}</span></td>
              <td><div className="row-actions">{canApprove && !simulation && row.status === 'pending' && !row.can_decide &&
                <small>待另一位审核人复核</small>}{canApprove && (simulation ? row.can_decide !== false : row.can_decide === true) && row.status === 'pending' && (confirmRow('approval:' + row.id) ?? <>
                <button className="small primary" disabled={locked} onClick={
                  /** 展示批准确认。无参数，无返回值，无异常。 */
                  () => setPending({
                    id: 'approval:' + row.id, revision: actions.revision, label: '批准', submit:
                      /** 提交批准决定。无参数，异步返回结果提示，接口异常交由控制器处理。 */
                      () => decide(row, true)
                  })}><Check />批准</button>
                <button className="small danger" disabled={locked} onClick={
                  /** 展示驳回确认。无参数，无返回值，无异常。 */
                  () => setPending({
                    id: 'approval:' + row.id, revision: actions.revision, label: '驳回', submit:
                      /** 提交驳回决定。无参数，异步返回结果提示，接口异常交由控制器处理。 */
                      () => decide(row, false)
                  })}><X />驳回</button>
              </>)}<button className="link" onClick={
                /** 回查退款事件。无参数，无返回值，无异常。 */
                () => locate('trace_id', row.trace_id)}>追踪<ArrowUpRight /></button></div></td>
            </tr>)}</tbody></table></div>}
    </section>
    {business.mode === 'connected' && <Operations review={canApprove} {...{ actions, locate }} />}
  </div>
}

/** 允许管理员在空库创建合成商品和独立模拟订单。@param props 操作控制器和审计定位函数。@returns 按需展开的数据录入区。@throws 无。 */
function Fixtures({ actions, locate }: { actions: Actions, locate: Locate }) {
  const key = useRef(newId())
  const [code, setCode] = useState('')
  const [saved, setSaved] = useState<{ product_id: string, request_id: string }>()
  /** 使用整数分登记，仅送往管理员商品入口，成功后清空价格字段。@param e 表单提交事件。@returns 无。@throws 无。 */
  function register(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    const fields = Object.fromEntries(new FormData(form))
    const payload = { ...fields, amount_cents: Number(fields.amount_cents), floor_cents: Number(fields.floor_cents), currency: 'USD' }
    void actions.run(
      /** 录入模拟商品并销毁价格草稿。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const item = await api<{ product_id: string, request_id: string }>('/api/admin/products', { method: 'POST', body: JSON.stringify(payload) })
        form.reset()
        key.current = newId()
        setCode(item.product_id)
        setSaved(item)
        return '已登记模拟商品 ' + item.product_id
      })
  }
  /** 提交稳定幂等号，网络失败重试应返回同一订单。@param e 订单表单事件。@returns 无。@throws 无。 */
  function create(e: React.FormEvent) {
    e.preventDefault()
    void actions.run(
      /** 创建独立模拟订单。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const result = await api<{ id: string }>('/api/admin/simulated-orders', {
          method: 'POST', body: JSON.stringify({ product_id: code.trim(), idempotency_key: key.current }),
        })
        key.current = newId()
        return '已创建模拟订单 ' + result.id
      })
  }
  return <details className="panel audit-fixtures">
    <summary>创建模拟订单或登记商品</summary>
    <form className="toolbar" onSubmit={create}>
      <label className="field">已有商品编码<input value={code} required maxLength={96} disabled={actions.busy}
        onChange={
          /** 切换商品并重置幂等号。参数为值变更事件，无返回值，无异常。 */
          e => { setCode(e.target.value); key.current = newId() }} /></label>
      <button disabled={actions.busy || !code.trim()} className="primary">创建模拟订单</button>
    </form>
    <hr className="divider" />
    <form className="form-grid" onSubmit={register} autoComplete="off">
      <label className="full">新商品编码<input required name="product_id" maxLength={96} /></label>
      <label>售价（美分）<input type="number" required min={1} max={2000000000} name="amount_cents" /></label>
      <label>内部底价（美分）<input type="number" required min={0} max={2000000000} name="floor_cents" /></label>
      <label>公开说明<textarea required name="reference" maxLength={2048} /></label>
      <label>员工说明<textarea required name="staff_reference" maxLength={2048} /></label>
      <div className="form-actions">{saved && <button type="button" onClick={
        /** 查看商品登记事件。无参数，无返回值，无异常。 */
        () => locate('request_id', saved.request_id)}>查看 {saved.product_id} 登记事件</button>}
        <button disabled={actions.busy} type="submit">登记模拟商品</button></div>
    </form>
  </details>
}
