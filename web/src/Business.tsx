import { useState, type FormEvent } from 'react'
import { ArrowUpRight, History, RefreshCw, Unplug } from 'lucide-react'
import { api } from './api'
import { ReadState, roles, stamp, useRead, type Actions } from './AuditControls'
import type { Locate } from './EventExplorer'

export type Business = {
  mode: 'simulation' | 'connected' | 'disabled', configured: boolean, dual_control: boolean,
  can_simulate: boolean, provider: string | null,
}
const stages = { processing: '处理中', uncertain: '回执待确认', succeeded: '已完成', failed: '执行失败' }
type RecordItem = { role?: string, user_id?: string | null, policy_version?: number, status: keyof typeof stages, reason: string, request_id: string, trace_id: string, created_at: string }
export type Operation = RecordItem & {
  id: string, kind: 'coupon' | 'refund', resource_id: string, approval_id?: string, updated_at: string,
}

/** 以店铺绑定通道控制业务入口。@param props 含服务端返回的 Business 模式。@returns 模式提示区。@throws 无。 */
export function BusinessPanel({ business }: { business: Business }) {
  if (business.mode === 'disabled') return <section className="panel stack">
    <h2><Unplug />业务通道未就绪</h2><p>本店尚无可用的业务连接。请由部署管理员核对店铺绑定与通道配置。</p>
  </section>
  return <div className="notice info between">
    <strong>{business.mode === 'simulation' ? '模拟业务 · 本地账本' : '已连接 · ' + business.provider}</strong>
    <span>{business.dual_control ? '退款需另一位审核人复核' : '管理员可复核本人申请'}</span>
  </div>
}

/** 按订单标识请求渠道的支付快照，浏览器没有金额输入。@param props 含操作控制器和布尔锁。@returns 同步表单。@throws 无。 */
export function SyncOrder({ actions, locked }: { actions: Actions, locked: boolean }) {
  const [order, setOrder] = useState('')
  /** 只提交订单编号，回读列表作为后续审批依据。@param event 表单提交事件。@returns 无。@throws 无，异常由控制器呈现。 */
  function sync(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void actions.run(
      /** 向本店的固定业务渠道取单。无参数，异步返回反馈字符串，接口失败抛出请求异常。 */
      async () => {
        const result = await api<{ id: string, version: number }>('/api/business/orders/sync', {
          method: 'POST', body: JSON.stringify({ order_id: order.trim() }),
        })
        return '渠道快照已同步 · ' + result.id + ' · v' + result.version
      })
  }
  return <form className="panel toolbar" onSubmit={sync}>
    <label className="field">渠道订单编号<input value={order} disabled={locked} required maxLength={96} onChange={
      /** 更新查询编号。参数为输入变更事件，无返回值，无异常。 */
      e => setOrder(e.target.value)} /></label>
    <button className="primary" disabled={locked || !order.trim()}><RefreshCw />同步订单</button>
  </form>
}

type Evidence = {
  operation: Operation, provider: string, audit_request_id: string,
  approval: { requested_by: string, decided_by: string | null } | null,
  receipt: { receipt_id: string, amount_cents: number, currency: string } | null,
}

/** 由复核角色主动查阅受限证据，避免列表刷新重复生成调阅审计。@param props 操作编号字符串、控制器和审计定位函数。@returns 受限证据区。@throws 无。 */
function EvidencePanel({ id, actions, locate }: { id: string, actions: Actions, locate: Locate }) {
  const [details, setDetails] = useState<Evidence>()
  /** 对单笔业务发起一次可审计调阅。无参数，无返回值，失败由控制器展示。 */
  function inspect() {
    void actions.run(
      /** 校验回执与操作号归属。无参数，异步无返回值，编号错配或读取失败时抛错。 */
      async () => {
        const result = await api<Evidence>('/api/business/operations/' + encodeURIComponent(id) + '/evidence')
        if (result.operation.id !== id) throw new Error('证据与所选操作不符。')
        setDetails(result)
      })
  }
  if (!details) return <button disabled={actions.busy} onClick={inspect}>调阅核对凭证</button>
  const receipt = details.operation.status === 'succeeded' ? details.receipt : null
  return <div className="stack">
    <div className="between"><h3>核对凭证 · {details.provider}</h3>
      <button onClick={
        /** 主动收起并清除受限信息。无参数，无返回值，无异常。 */
        () => setDetails(undefined)}>收起凭证</button></div>
    <dl className="kv">
      {details.approval && <><dt>申请人</dt><dd className="mono">{details.approval.requested_by}</dd>
        <dt>复核人</dt><dd className="mono">{details.approval.decided_by ?? '待复核'}</dd></>}
      <dt>渠道回执</dt><dd className="mono">{receipt?.receipt_id ?? '无已确认回执'}</dd>
      {receipt && <><dt>已确认金额</dt><dd>{receipt.currency} {(receipt.amount_cents / 100).toFixed(2)}</dd></>}
    </dl>
    <button className="link" onClick={
      /** 进入此调阅行为对应的审计事件。无参数，无返回值，无异常。 */
      () => locate('request_id', details.audit_request_id)}>查看调阅事件<ArrowUpRight /></button>
  </div>
}

/** 仅查询既有写入的结果，保留每次回执和对应审计入口。@param props 含操作控制器、审计定位函数。@returns 回执列表与历史。@throws 无。 */
export function Operations({ actions, locate, review = false, settled }: {
  actions: Actions, locate: Locate, review?: boolean, settled?: (before: Operation, after: Operation) => void,
}) {
  const [offset, setOffset] = useState(0)
  const size = 20
  const [selection, select] = useState('')
  const [pending, setPending] = useState(false)
  const query = useRead<{ items: Operation[] }>('/api/business/operations?limit=' + (size + 1) + '&offset=' + offset, actions.revision)
  const items = query.data?.items.slice(0, size).filter(
    /** 仅保留需要进一步确认的操作。参数为渠道操作对象，返回是否显示，无异常。 */
    row => !pending || unsettled(row.status))
  const active = items?.find(
    /** 绑定当前选择与回读记录。参数为渠道操作对象，返回标识是否相同，无异常。 */
    row => row.id === selection)
  const history = useRead<{ items: RecordItem[] }>(active ? '/api/business/operations/' + encodeURIComponent(active.id) + '/history' : '', actions.revision)
  /** 判断能否继续查证。@param status 渠道状态枚举。@returns 是否未达终态。@throws 无。 */
  function unsettled(status: Operation['status']) { return status === 'uncertain' || status === 'processing' }
  /** 请求核对既有操作，绝不重发领券或退款。@param id 渠道操作号字符串。@returns 无。@throws 无，错误由控制器显示。 */
  function reconcile(id: string) {
    const before = items?.find(
      /** 保存核对前的请求标识，关联当前工具结果。参数为操作对象，返回是否匹配，无异常。 */
      item => item.id === id)
    select(id)
    setPending(false)
    void actions.run(
      /** 核对状态，仅成功终态给出正向反馈。无参数，异步返回提示文本，异常或未完成时抛出错误。 */
      async () => {
        const reply = await api<Operation>('/api/business/operations/' + encodeURIComponent(id) + '/reconcile', { method: 'POST' })
        if (before && reply.id === id) settled?.(before, reply)
        if (reply.status !== 'succeeded') throw new Error('渠道核对 · ' + (stages[reply.status] ?? '待确认'))
        return '渠道已确认完成 · ' + id
      })
  }
  return <section className="panel stack">
    <div className="panel-head"><h2><History />业务回执</h2>
      <label className="check"><input type="checkbox" checked={pending} onChange={
        /** 切换未完成状态条件。参数为勾选事件，无返回值，无异常。 */
        e => setPending(e.target.checked)} />本页仅看待确认</label></div>
    {!items ? <ReadState {...query} retry={actions.reload} /> : !items.length ? <p className="empty">暂无匹配的渠道操作</p> :
      <div className="table-wrap"><table><thead><tr><th>最后更新</th><th>业务对象</th><th>操作编号</th><th>回执状态</th><th>操作</th></tr></thead>
        <tbody>{items.map(
          /** 渲染本店的操作与最新状态。参数为渠道操作对象，返回表格行，无异常。 */
          row => <tr key={row.id} className={active === row ? 'selected' : ''}>
            <td>{stamp(row.updated_at)}</td><td>{row.kind === 'refund' ? '退款' : '发券'} · {row.resource_id}</td>
            <td className="mono">{row.id}{row.approval_id && <small className="audit-ref">申请 {row.approval_id}</small>}</td>
            <td><span className={'badge ' + (unsettled(row.status) ? 'warning' : row.status === 'succeeded' ? 'success' : 'danger')}>{stages[row.status]}</span>
              {row.reason && <small className="audit-ref">{row.reason}</small>}</td>
            <td><div className="row-actions">
              {unsettled(row.status) && <button className="small" disabled={actions.busy || query.loading} onClick={
                /** 核对当前操作。无参数，无返回值，无异常。 */
                () => reconcile(row.id)}>核对回执</button>}
              <button className="link" aria-pressed={active === row} onClick={
                /** 查看或收起该业务操作的回执记录。无参数，无返回值，无异常。 */
                () => select(active === row ? '' : row.id)}>回执历史</button>
            </div></td>
          </tr>)}</tbody></table></div>}
    {(offset > 0 || (query.data?.items.length ?? 0) > size) && <div className="between">
      <small>第 {1 + offset / size} 页 · 未确认操作优先</small>
      <div className="actions"><button disabled={!offset || query.loading || actions.busy} onClick={
        /** 返回上一组操作。无参数，无返回值，无异常。 */
        () => { select(''); setOffset(offset - size) }}>上一页</button>
        <button disabled={(query.data?.items.length ?? 0) <= size || query.loading || actions.busy} onClick={
          /** 查看下一组操作。无参数，无返回值，无异常。 */
          () => { select(''); setOffset(offset + size) }}>下一页</button></div>
    </div>}
    {active && <div className="inset stack"><h3>操作 {active.id}</h3>
      {review && <EvidencePanel key={active.id + active.request_id} id={active.id} {...{ actions, locate }} />}
      {!history.data ? <ReadState {...history} retry={actions.reload} /> : !history.data.items.length ? <small>暂无回执记录</small> :
        <ol className="timeline">{history.data.items.map(
          /** 展示服务端给出的状态变化。参数为回执对象和数字索引，返回时间线项，无异常。 */
          (entry, index) => <li key={entry.request_id + index}><strong>{stages[entry.status]}</strong><time>{stamp(entry.created_at)}</time>
            <p>{entry.reason}</p>{entry.role && <small>{roles[entry.role] ?? entry.role} {entry.user_id} · 策略 v{entry.policy_version}</small>}
            <p><button className="link" onClick={
              /** 按请求编号核对审计证据。无参数，无返回值，无异常。 */
              () => locate('request_id', entry.request_id)}>{entry.request_id}<ArrowUpRight /></button></p>
          </li>)}</ol>}
    </div>}
  </section>
}
