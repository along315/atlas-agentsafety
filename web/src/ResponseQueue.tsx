import { useState } from 'react'
import { ArrowUpRight, Check } from 'lucide-react'
import { api } from './api'
import { ReadState, stamp, useRead, type Actions } from './AuditControls'
import type { Locate } from './EventExplorer'

type Ticket = { id: string, trace_id: string, request_id: string, code: string, reason: string, resolved: boolean, created_at: string }

/** 查询并处理风险转人工队列。@param props 操作控制器和追踪定位回调。@returns 工单筛选与结单区域。@throws 无。 */
export function ResponseQueue({ actions, locate }: { actions: Actions, locate: Locate }) {
  const queue = useRead<{ items: Ticket[] }>('/api/handoffs', actions.revision)
  const [filter, setFilter] = useState('all')
  const [confirm, setConfirm] = useState('')
  const items = queue.data?.items.filter(
    /** 按处理进度筛选工单。记录对象 item，返回匹配布尔值，无异常。 */
    item => filter === 'all' || String(item.resolved) === filter)
  /** 由服务端复核工单是否仍未处理，冲突也刷新列表。@param id 工单编号字符串。@returns 无。@throws 无。 */
  function resolve(id: string) {
    void actions.run(
      /** 提交人工处置并回读。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        await api('/api/handoffs/' + encodeURIComponent(id) + '/resolve', { method: 'POST' })
        setConfirm('')
        return '工单已处理'
      })
  }
  return <section className="panel">
    <div className="panel-head"><h2>人工处理队列</h2>
      <select value={filter} aria-label="处理状态" onChange={
        /** 选择处理状态。参数为值变更事件，无返回值，无异常。 */
        e => setFilter(e.target.value)}>
        <option value="all">全部工单</option><option value="false">待处理</option><option value="true">已处理</option></select></div>
    {!items ? <ReadState {...queue} retry={actions.reload} /> : !items.length ? <div className="empty">暂无此状态的工单</div> :
      <div className="table-wrap"><table><thead><tr><th>发生时间</th><th>转交原因</th><th>追踪编号</th><th>处理状态</th><th>操作</th></tr></thead>
        <tbody>{items.map(
          /** 展示工单原因与编号。记录对象 item，返回界面节点，无异常。 */
          item => <tr key={item.id}><td>{stamp(item.created_at)}</td><td className="wrap">{item.reason}</td>
            <td className="wrap"><button className="link mono" onClick={
              /** 查看风险追踪。无参数，无返回值，无异常。 */
              () => locate('trace_id', item.trace_id)}>{item.trace_id}<ArrowUpRight /></button></td>
            <td><span className={'badge ' + (item.resolved ? 'success' : 'warning')}>{item.resolved ? '已处理' : '待处理'}</span></td>
            <td>{item.resolved ? '—' : confirm === item.id ? <div className="row-actions">
              <button className="small primary" disabled={actions.busy} onClick={
                /** 提交结单。无参数，无返回值，无异常。 */
                () => resolve(item.id)}>确认结单</button>
              <button className="small" onClick={
                /** 取消结单。无参数，无返回值，无异常。 */
                () => setConfirm('')}>返回</button>
            </div> : <button className="small" onClick={
              /** 展示结单确认。无参数，无返回值，无异常。 */
              () => setConfirm(item.id)}><Check />标记已处理</button>}</td></tr>)}
        </tbody></table></div>}
  </section>
}

/** 查询本人运行预算，不对其他账号的审计事件发请求。@param props 本人追踪编号和控制器。@returns 本次用量。@throws 无。 */
export function Usage({ trace, actions }: { trace: string, actions: Actions }) {
  const run = useRead<{ tokens: number, calls: number, steps: number, stopped: string | null }>('/api/runs/' + encodeURIComponent(trace), actions.revision)
  return run.data ? <div className="row"><span className="tag">{run.data.tokens} Token</span>
    <span className="tag">{run.data.calls} 次工具调用</span><span className="tag">{run.data.steps} 步</span>
    {run.data.stopped && <span className="badge danger">已停止 · {run.data.stopped}</span>}</div> : <ReadState {...run} retry={actions.reload} />
}
