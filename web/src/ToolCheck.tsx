import { useState, type FormEvent } from 'react'
import { ArrowRight, BadgeCheck, Wrench } from 'lucide-react'
import { api } from './api'
import { newId, type Actions } from './AuditControls'
import { Usage } from './ResponseQueue'
import { amount } from './Refunds'
import type { Locate } from './EventExplorer'
import type { Policy } from './Inspection'

const available: Record<string, string> = { quote: '查询报价', coupon: '领取优惠券', refund_status: '查询退款状态' }
const states = { paid: '已支付', cancelled: '已取消', refunded: '已退款' }
type ToolResult = {
  request_id: string, trace_id: string, status: string,
  card?: { order_id: string, status: keyof typeof states } | { amount_cents: number, currency: string, product_id: string, coupon_id?: string },
}
type Rpc = { result?: { structuredContent: ToolResult }, error?: { message: string } }

/** 由角色清单限定可调用的业务工具，区分平台卡片与模型可见引用。@param props 含策略、操作控制器和定位函数。@returns 工具核验区。@throws 无。 */
export function ToolCheck({ policy, actions, locate }: { policy: Policy, actions: Actions, locate: Locate }) {
  const tools = policy.tools.filter(
    /** 仅保留当前账号的卡片工具。字符串参数 key，返回工具名或空值，无异常。 */
    key => available[key])
  const [name, setName] = useState(tools[0])
  const [mcp, setMcp] = useState(false)
  const [result, setResult] = useState<ToolResult>()
  const [trace, setTrace] = useState('')
  const [stored, setStored] = useState<ToolResult['card']>()
  const order = name === 'refund_status'
  const card = result?.card ?? stored

  /** 用当前会话凭请求标识读取本人卡片，不能将金额并入 MCP 响应。@param id 请求编号字符串。@returns 无。@throws 无。 */
  function readCard(id: string) {
    void actions.run(
      /** 读取本人业务卡片。无参数，异步无返回值，接口异常交由控制器处理。 */
      async () => {
        const record = await api<Pick<ToolResult, 'card'>>('/api/cards/' + encodeURIComponent(id))
        setStored(record.card)
      })
  }

  /** 仅通过所选授权路径发起调用。@param e 表单提交事件。@returns 无。@throws 无，错误由控制器处理。 */
  function invoke(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setResult(undefined)
    setStored(undefined)
    const data = new FormData(e.currentTarget)
    const params = { name, ...(trace.trim() ? { trace_id: trace.trim() } : {}), arguments: { [order ? 'order_id' : 'product_id']: String(data.get('resource')).trim() } }
    void actions.run(
      /** 按指定协议执行工具。无参数，异步无返回值，接口异常交由控制器处理。 */
      async () => {
        if (mcp) {
          const rpc = await api<Rpc>('/api/mcp', {
            method: 'POST', body: JSON.stringify({ jsonrpc: '2.0', id: newId(), method: 'tools/call', params }),
          })
          if (!rpc.result) throw new Error(rpc.error?.message ?? '工具未返回引用')
          setResult(rpc.result.structuredContent)
        } else {
          setResult(await api<ToolResult>('/api/tools/invoke', { method: 'POST', body: JSON.stringify(params) }))
        }
      })
  }
  return <div className="grid-2">
    <form className="panel stack" onSubmit={invoke} onChange={
      /** 清除前次核验结果。无参数，无返回值，无异常。 */
      () => setResult(undefined)}>
      <h2><Wrench size={18} /> 调用设置</h2>
      <label>调用通道<select value={mcp ? 'mcp' : 'direct'} disabled={actions.busy} onChange={
        /** 切换工具通道。参数为值变更事件，无返回值，无异常。 */
        e => setMcp(e.target.value === 'mcp')}>
        <option value="direct">平台工具</option><option value="mcp">MCP · tools/call</option></select></label>
      <label>授权工具<select value={name} onChange={
        /** 选择授权工具。参数为值变更事件，无返回值，无异常。 */
        e => setName(e.target.value)} disabled={actions.busy}>
        {tools.map(
          /** 生成允许的工具选项。字符串参数 key，返回界面节点，无异常。 */
          key => <option key={key} value={key}>{available[key]}</option>)}</select></label>
      <label>{order ? '订单编号' : '商品编码'}<input key={name} required maxLength={96} name="resource" disabled={actions.busy} defaultValue={order ? '' : 'TRAVEL-01'} /></label>
      <label>追踪编号（可选）<input value={trace} maxLength={96} disabled={actions.busy} onChange={
        /** 更新追踪号。参数为值变更事件，无返回值，无异常。 */
        e => setTrace(e.target.value)} placeholder="复用同一追踪可核对工具调用预算" /></label>
      <div className="form-actions"><button className="primary" disabled={!name || actions.busy}>{available[name] ?? '无可用工具'}</button></div>
    </form>
    <section className="panel stack" aria-live="polite"><h2>{mcp ? stored ? '本人业务卡片' : '模型可见引用' : '业务卡片'}</h2>
      {result ? <>
        <div className="verdict pass"><BadgeCheck /><div><strong>{available[name]} · 已核验</strong>
          {card && ('order_id' in card ? <p>{card.order_id} · {states[card.status]}</p> : <>
            <p>{card.product_id}</p><strong className="audit-rate">{amount(card)}</strong>
            {card.coupon_id && <p className="mono">券号 {card.coupon_id}</p>}</>)}</div></div>
        <dl className="kv"><dt>追踪编号</dt><dd className="mono">{result.trace_id}</dd><dt>请求编号</dt><dd className="mono">{result.request_id}</dd></dl>
        <Usage actions={actions} trace={result.trace_id} />
        {mcp && !stored && <button disabled={actions.busy} onClick={
          /** 调用本人卡片读取入口。无参数，无返回值，无异常。 */
          () => readCard(result.request_id)}>读取本人卡片</button>}
        <button onClick={
          /** 定位工具审计事件。无参数，无返回值，无异常。 */
          () => locate('request_id', result.request_id)}>查看事件<ArrowRight /></button>
      </> : <div className="empty">请先发起工具调用。</div>}
    </section>
  </div>
}
