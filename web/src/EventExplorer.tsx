import { useRef, useState, type FormEvent } from 'react'
import { ArrowUpRight, ChevronLeft, ChevronRight, Fingerprint, Search, ShieldAlert, ShieldCheck, ShieldX } from 'lucide-react'
import { ReadState, roles, stamp, useRead, type Actions } from './AuditControls'

const risk = {
  low: ['低风险', 'success', 'var(--series-1)'],
  medium: ['中风险', 'warning', 'var(--series-4)'],
  high: ['高风险', 'danger', 'var(--series-5)'],
}
const stages: Record<string, string> = {
  input: '用户输入', output: '模型输出', tool: '工具调用', mcp: 'MCP 工具', context: '检索上下文',
  approval: '人工审批', sandbox: '隔离执行', policy: '策略变更', regression: '安全回归',
}
const levels = Object.keys(risk) as (keyof typeof risk)[]
const size = 8
export type AuditEvent = {
  request_id: string, trace_id: string, level: keyof typeof risk, stage: string, role: string,
  code: string, allowed: boolean, action: string, reason: string, policy_version: number,
  created_at: string, steps: string[], user_id: string | null,
}
type Events = {
  total: number, items: AuditEvent[],
  summary: { low: number, medium: number, high: number, alerts: number, pending: number, blocked: number },
}
export type Target = { field: 'trace_id' | 'request_id', value: string }
export type Locate = (field: Target['field'], value: string) => void
type Props = { actions: Actions, locate: Locate }
type Alert = { id: string, code: string, reason: string, count: number, last_seen: string, trace_id: string }

/** 风险标签同时显示文字和颜色。@param props 含风险分级枚举。@returns 风险标记节点。@throws 无。 */
export function RiskTag({ level }: { level: AuditEvent['level'] }) {
  return <span className={'badge ' + risk[level][1]}>{risk[level][0]}</span>
}

/** 从当前授权范围的全量计数生成分布条。@param props 含后端统计对象。@returns 统计区域。@throws 无。 */
function Summary({ summary }: { summary: Events['summary'] }) {
  const total = summary.low + summary.medium + summary.high
  return <section className="panel audit-summary" aria-label="可见范围统计">
    <div className="spectrum">
      <div className="between"><h2>风险分布</h2><span className="muted">全部 {total.toLocaleString()} 条</span></div>
      <div className="risk-strip" aria-hidden="true">
        {levels.map(
          /** 按全量计数分配风险条宽度。字符串参数 level，返回界面节点，无异常。 */
          level => summary[level] > 0 && <span key={level} style={{
            width: summary[level] / total * 100 + '%', backgroundColor: risk[level][2],
          }} />)}
      </div>
      <div className="legend">{levels.map(
        /** 绘制风险图例与计数。字符串参数 level，返回界面节点，无异常。 */
        level => <span key={level}>
          <i className="swatch" style={{ background: risk[level][2] }} />{risk[level][0]} <b>{summary[level]}</b>
        </span>)}</div>
    </div>
    <div className="audit-number"><ShieldX /><span>已拦截</span><strong>{summary.blocked}</strong></div>
    <div className="audit-number"><ShieldAlert /><span>去重告警</span><strong>{summary.alerts}</strong></div>
    <div className="audit-number"><ShieldCheck /><span>待审批</span><strong>{summary.pending}</strong></div>
  </section>
}

/** 查看选择的决策，保留双向定位入口。@param props 含事件记录及编号查询函数。@returns 详情卡片。@throws 无。 */
function Detail({ event, locate }: { event: AuditEvent, locate: Locate }) {
  return <>
    <div className="panel-head"><h2>决策详情</h2><RiskTag level={event.level} /></div>
    <div className={'verdict ' + (event.allowed ? 'pass' : 'block')}>
      {event.allowed ? <ShieldCheck /> : <ShieldX />}<div><strong>{event.action}</strong><p>{event.reason}</p></div>
    </div>
    <dl className="kv">
      <dt>检测阶段</dt><dd>{stages[event.stage] ?? event.stage}</dd>
      <dt>访问身份</dt><dd>{roles[event.role] ?? event.role}{event.user_id && <small className="mono"> · {event.user_id}</small>}</dd>
      <dt>命中规则</dt><dd className="mono">{event.code}</dd>
      <dt>策略版本</dt><dd>v{event.policy_version}</dd>
    </dl>
    <h3>决策链</h3>
    <ol className="timeline">{event.steps.map(
      /** 展示决策链节点。字符串参数 step 和数字索引 i，返回界面节点，无异常。 */
      (step, i) =>
        <li key={i} className={i === event.steps.length - 1 && !event.allowed ? 'danger' : 'success'}><strong>{step}</strong></li>)}</ol>
    <div className="id-pair">
      <div className="between"><span>追踪编号</span><button className="link" onClick={
        /** 按追踪编号回查。无参数，无返回值，无异常。 */
        () => locate('trace_id', event.trace_id)}>查看同一追踪<ArrowUpRight /></button></div>
      <div className="mono">{event.trace_id}</div>
      <div className="between"><span>请求编号</span><button className="link" onClick={
        /** 按请求编号查询。无参数，无返回值，无异常。 */
        () => locate('request_id', event.request_id)}>定位请求<ArrowUpRight /></button></div>
      <div className="mono">{event.request_id}</div>
    </div>
  </>
}

/** 分页浏览事件并按精确编号筛选。@param props 含操作控制器、跨页定位回调和初始目标对象。@returns 审计主视图。@throws 无。 */
export function EventExplorer({ actions, locate, target }: Props & { target: Target }) {
  const [field, setField] = useState(target.field)
  const [draft, setDraft] = useState(target.value)
  const [filter, setFilter] = useState(target)
  const [level, setLevel] = useState('')
  const [allowed, setAllowed] = useState('')
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState('')
  const details = useRef<HTMLElement>(null)
  const params = new URLSearchParams({ limit: String(size), offset: String(page * size) })
  if (filter.value) params.set(filter.field, filter.value)
  if (level) params.set('level', level)
  if (allowed) params.set('allowed', allowed)
  const result = useRead<Events>('/api/events?' + params, actions.revision)
  const { data } = result
  const event = data?.items.find(
    /** 匹配当前选中的请求。记录对象 item，返回匹配布尔值，无异常。 */
    item => item.request_id === selected) ?? data?.items[0]
  const filtered = Boolean(level || allowed || filter.value || page)

  /** 仅在提交后发送完整编号，避免逐字触发查询。@param e 表单提交事件。@returns 无。@throws 无。 */
  function search(e: FormEvent) {
    e.preventDefault()
    setFilter({ field, value: draft.trim() })
    setPage(0)
  }

  /** 恢复本店全部可见事件。@returns 无参数，无返回值。@throws 无。 */
  function reset() {
    setFilter({ field: 'trace_id', value: '' })
    setDraft('')
    setField('trace_id')
    setAllowed('')
    setLevel('')
    setPage(0)
    setSelected('')
  }

  /** 小屏中把焦点带到表格下方的详情。@param id 请求编号字符串。@returns 无。@throws 无。 */
  function select(id: string) {
    setSelected(id)
    if (matchMedia('(max-width: 1180px)').matches) details.current?.focus()
  }
  return <>
    {data && <Summary summary={data.summary} />}
    <div className="audit-layout">
      <section className="panel audit-table">
        <div className="panel-head"><h2>事件记录 {data && <small> · {data.total} 条</small>}</h2>
          <div className="actions">
            <select aria-label="风险等级" value={level} onChange={
              /** 更新风险筛选并回到首页。参数为值变更事件，无返回值，无异常。 */
              e => { setLevel(e.target.value); setPage(0) }}>
              <option value="">全部风险</option>{levels.map(
                /** 生成风险选项。字符串参数 l，返回界面节点，无异常。 */
                l => <option key={l} value={l}>{risk[l][0]}</option>)}</select>
            <select aria-label="决策结果" value={allowed} onChange={
              /** 更新决策筛选并回到首页。参数为值变更事件，无返回值，无异常。 */
              e => { setAllowed(e.target.value); setPage(0) }}>
              <option value="">全部结果</option><option value="false">拦截</option><option value="true">放行</option>
            </select>
          </div>
        </div>
        <form className="toolbar audit-search" onSubmit={search}>
          <select aria-label="编号类型" value={field} onChange={
            /** 选择精确查询字段。参数为值变更事件，无返回值，无异常。 */
            e => setField(e.target.value as Target['field'])}>
            <option value="trace_id">追踪编号</option><option value="request_id">请求编号</option>
          </select>
          <input aria-label="完整编号" placeholder="输入完整编号" value={draft} onChange={
            /** 更新待查询编号。参数为值变更事件，无返回值，无异常。 */
            e => setDraft(e.target.value)} />
          <button type="submit"><Search />查询</button>
          {(filtered || draft) && <button type="button" className="link" onClick={reset}>重置</button>}
        </form>
        {!data && <ReadState {...result} retry={actions.reload} />}
        {data && <>
          {data.items.length ? <div className="table-wrap"><table aria-label="事件记录">
            <thead><tr><th>发生时间</th><th>阶段与原因</th><th>风险等级</th><th>决策</th></tr></thead>
            <tbody>{data.items.map(
              /** 渲染事件及当前选中状态。记录对象 item，返回界面节点，无异常。 */
              item => <tr key={item.request_id}
                className={item === event ? 'selected' : ''} onClick={
                  /** 选中事件表格行。无参数，无返回值，无异常。 */
                  () => select(item.request_id)}>
                <td><time dateTime={item.created_at}>{stamp(item.created_at)}</time></td>
                <td className="wrap"><button className="link" aria-pressed={item === event} onClick={
                  /** 选择事件并避免重复触发行操作。参数为点击事件，无返回值，无异常。 */
                  e => { e.stopPropagation(); select(item.request_id) }}>
                  {stages[item.stage] ?? item.stage}</button><span className="audit-ref mono" title={item.request_id}>#{item.request_id.slice(0, 8)}</span><small>{item.reason}</small></td>
                <td><RiskTag level={item.level} /></td><td><span className={'status ' + (item.allowed ? 'success' : 'danger')}>{item.allowed ? '放行' : '拦截'}</span></td>
              </tr>)}</tbody></table></div> : <div className="empty">{filtered ? '没有符合条件的事件，请调整筛选。' : '暂无事件，执行一次安全检测即可生成记录。'}</div>}
          {(data.total > size || page > 0) && <div className="pagination">
            <button className="small" disabled={!page} onClick={
              /** 定位上一页。无参数，无返回值，无异常。 */
              () => setPage(page - 1)}><ChevronLeft />上一页</button>
            <span>第 {page + 1} / {Math.ceil(data.total / size)} 页</span>
            <button className="small" disabled={(page + 1) * size >= data.total} onClick={
              /** 定位下一页。无参数，无返回值，无异常。 */
              () => setPage(page + 1)}>下一页<ChevronRight /></button>
          </div>}
        </>}
      </section>
      <section className="panel audit-detail" aria-label="决策详情" tabIndex={-1} ref={details}>
        {event ? <Detail event={event} locate={locate} /> : <div className="empty"><Fingerprint /> 选择事件查看决策链</div>}
      </section>
    </div>
  </>
}

/** 按合并后的风险告警回查最近一次追踪。@param props 操作控制器和定位函数。@returns 告警表格。@throws 无。 */
export function Alerts({ actions, locate }: Props) {
  const result = useRead<{ items: Alert[] }>('/api/alerts', actions.revision)
  const backlog = useRead<{ pending: number, oldest: string | null }>('/api/audit/backlog', actions.revision)
  const [search, setSearch] = useState('')
  const visible = result.data?.items.filter(
    /** 按告警原因和规则代码匹配。记录对象 item，返回匹配布尔值，无异常。 */
    item => (item.code + item.reason).toLowerCase().includes(search.trim().toLowerCase()))
  return <section className="panel">
    <div className="panel-head"><h2>按规则聚合</h2><label className="search"><Search />
      <input type="search" aria-label="筛选告警" placeholder="规则代码、告警原因" value={search} onChange={
        /** 更新告警关键词。参数为值变更事件，无返回值，无异常。 */
        e => setSearch(e.target.value)} /></label></div>
    {backlog.data ? <div className="notice info">审计待归档 {backlog.data.pending} 条 {backlog.data.oldest && '· 最早 ' + stamp(backlog.data.oldest)}</div> : <ReadState {...backlog} retry={actions.reload} />}
    {!visible ? <ReadState {...result} retry={actions.reload} /> : !visible.length ? <div className="empty">没有匹配的告警</div> :
      <div className="table-wrap"><table><thead><tr><th>规则</th><th>原因</th><th>命中次数</th><th>最近发生</th><th>关联事件</th></tr></thead>
        <tbody>{visible.map(
          /** 展示规则命中与最近发生时间。记录对象 item，返回界面节点，无异常。 */
          item => <tr key={item.id}><td className="mono">{item.code}</td><td className="wrap">{item.reason}</td>
            <td><span className="badge warning">{item.count} 次</span></td><td>{stamp(item.last_seen)}</td>
            <td><button className="link" onClick={
              /** 定位最近告警追踪。无参数，无返回值，无异常。 */
              () => locate('trace_id', item.trace_id)}>查看追踪<ArrowUpRight /></button></td></tr>)}</tbody></table></div>}
  </section>
}
