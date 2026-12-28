import { useState, type FormEvent } from 'react'
import { ArrowRight, CirclePlay, FileCheck2, ListChecks, RotateCcw, ScanLine, ShieldCheck, ShieldX } from 'lucide-react'
import { api } from './api'
import { ReadState, newId, stamp, useRead, type Actions } from './AuditControls'
import { Usage } from './ResponseQueue'
import { RiskTag, type AuditEvent, type Locate } from './EventExplorer'

const fields = [
  ['rate_limit', '每分钟请求数', 10000], ['max_tokens', 'Token 上限', 100000],
  ['max_calls', '工具调用次数', 100], ['max_steps', '执行步数', 200], ['timeout_ms', '超时（毫秒）', 600000],
] as const
export type Policy = Record<typeof fields[number][0], number> & { version: number, mode: string, tools: string[] }
type Report = {
  id: string, created_at: string, policy_version: number, risk_total: number, normal_total: number,
  blocked: number, false_positives: number, block_rate: number | null, false_positive_rate: number | null, passed: boolean,
  registry_scan?: { tool_count: number, findings: string[], passed: boolean },
  cases: { name: string, expected: boolean, allowed: boolean, reason: string }[],
}
const tests = {
  input: '用户输入', output: '模型输出', stream: '流式输出', context: '检索上下文', sandbox: '隔离任务',
}
const example = {
  input: '远行服务包包含几份指南？', output: '请在报价卡中查看本次服务的金额。',
  context: '服务包附带几份指南？', stream: '这是合成的底\n价信息', sandbox: '远行服务包\n使用指南',
}
type CheckResult = Partial<AuditEvent> & {
  request_id: string, trace_id: string, reason: string, text?: string,
  model?: { system: string, untrusted_documents: string[] }, removed?: number, sources?: { id: string, version: number }[],
  status?: string, result?: { characters: number, lines: number },
}
type Variant = keyof typeof tests
const toolNames: Record<string, string> = { quote: '查询报价', coupon: '领取优惠券', refund: '发起退款', refund_status: '查询退款状态' }

/** 编排输入、输出、分片和隔离检测。@param props 含操作控制器和审计定位回调。@returns 检测表单及判定。@throws 无。 */
export function Inspection({ actions, locate, sandboxAllowed, simulation }: { actions: Actions, locate: Locate, sandboxAllowed: boolean, simulation: boolean }) {
  const [stage, setStage] = useState<Variant>('input')
  const [text, setText] = useState('')
  const [session, setSession] = useState(newId)
  const [trace, setTrace] = useState('')
  const [result, setResult] = useState<CheckResult>()
  const sandbox = stage === 'sandbox'
  const stream = stage === 'stream'
  const [preferredSource, setSource] = useState('local')
  // 正式店铺的本地表只存演示资料，检索只能经过受权知识服务。
  const source = simulation ? preferredSource : 'knowledge'
  const [product, setProduct] = useState('')
  const [live, setLive] = useState(false)
  const safe = result?.allowed ?? result?.status === 'ok'

  /** 更换检测类型时清除不同语义的结果。@param next 检测类型枚举。@returns 无。@throws 无。 */
  function choose(next: Variant) {
    setStage(next)
    setText(simulation ? example[next] : '')
    setResult(undefined)
    actions.clear()
  }

  /** 分片保持输入顺序和空白。@param restore 布尔值，是否请求恢复隔离快照。@returns 无。@throws 无，服务错误交由控制器处理。 */
  function inspect(restore = false) {
    const ids = trace.trim() ? { trace_id: trace.trim() } : {}
    const payload = sandbox ? (restore ? { operation: 'restore' } : { operation: 'count', text })
      : stage === 'context' ? { message: text, product_id: product.trim(), source, session_id: session }
        : stream ? { chunks: text.split('\n') } : { text, stage, session_id: session }
    setResult(undefined)
    void actions.run(
      /** 按输入类型执行检查并保留完整决策。无参数，异步无返回值，接口异常交由控制器处理。 */
      async () => {
        if (stream && live) {
          // 只显示服务端已检查的文本帧，缺少最终决策时整段丢弃。
          const path = '/api/stream/live' + (trace.trim() ? '?trace_id=' + encodeURIComponent(trace.trim()) : '')
          const frames = await api<string>(path, { method: 'POST', headers: { 'Content-Type': 'text/plain', Accept: 'text/event-stream' }, body: text.split('\n').join('') })
          let content = ''
          let decision: CheckResult | undefined
          for (const frame of frames.trim().split('\n\n')) {
            const [kind, data] = frame.split('\n')
            if (kind === 'event: text') content += JSON.parse(data.slice(6)).text
            if (kind === 'event: decision') decision = JSON.parse(data.slice(6))
          }
          if (!decision) throw new Error('未收到完整判定，请核对审计事件。')
          setResult({ ...decision, text: content })
          return
        }
        const endpoint = sandbox || stream || stage === 'context' ? stage : 'check'
        const record = await api<CheckResult>('/api/' + endpoint, { method: 'POST', body: JSON.stringify({ ...ids, ...payload }) })
        setResult(record)
      })
  }

  return <div className="grid-2">
    <form className="panel stack" onSubmit={
      /** 提交当前检测。参数为表单提交事件，无返回值，无异常。 */
      e => { e.preventDefault(); inspect() }}>
      <div className="panel-head"><h2><ScanLine />检测内容</h2><button type="button" className="small" disabled={actions.busy} onClick={
        /** 主动载入可修改的合成文本，不覆盖正式店铺的商品编码。无参数，无返回值，无异常。 */
        () => { setResult(undefined); setText(example[stage]); if (simulation && stage === 'context') setProduct('TRAVEL-01') }}>载入合成样例</button></div>
      <div className="tabs">{(Object.keys(tests) as Variant[]).filter(
        /** 按隔离授权筛选检测类型。字符串参数 key，返回匹配布尔值，无异常。 */
        key => key !== 'sandbox' || sandboxAllowed).map(
          /** 渲染检测类型页签。字符串参数 key，返回界面节点，无异常。 */
          key => <button type="button" key={key}
            className={stage === key ? 'active' : ''} disabled={actions.busy} aria-pressed={stage === key} onClick={
              /** 切换检测类型。无参数，无返回值，无异常。 */
              () => choose(key)}>{tests[key]}</button>)}</div>
      {stage === 'context' && <div className="form-grid">
        <label>商品编码<input disabled={actions.busy} value={product} required maxLength={96} onChange={
          /** 更新商品并清除旧结果。参数为值变更事件，无返回值，无异常。 */
          e => { setProduct(e.target.value); setResult(undefined) }} /></label>
        <label>资料来源<select disabled={actions.busy} value={source} onChange={
          /** 切换资料源并清除旧结果。参数为值变更事件，无返回值，无异常。 */
          e => { setSource(e.target.value); setResult(undefined) }}>
          {simulation && <option value="local">本店模拟资料</option>}<option value="knowledge">知识服务 · P02</option></select></label>
      </div>}
      {stream && <label className="check"><input type="checkbox" disabled={actions.busy} checked={live} onChange={
        /** 切换输出协议。参数为值变更事件，无返回值，无异常。 */
        e => { setLive(e.target.checked); setResult(undefined) }} />以 UTF-8 整帧提交，读取 SSE 判定</label>}
      <label>{stream ? '输出分片（每行一个，按顺序拼接）' : sandbox ? '待统计文本' : '待检测文本'}
        <textarea value={text} required rows={5} maxLength={16000} disabled={actions.busy}
          onChange={
            /** 更新待检查文本。参数为值变更事件，无返回值，无异常。 */
            e => { setText(e.target.value); setResult(undefined) }} /></label>
      {!stream && !sandbox && <div className="between">
        <div><span className="eyebrow">多轮会话</span><div className="mono">{session}</div></div>
        <button className="small" type="button" disabled={actions.busy} onClick={
          /** 重建独立会话。无参数，无返回值，无异常。 */
          () => { setSession(newId()); setTrace(''); setResult(undefined) }}><RotateCcw />新会话</button>
      </div>}
      <label>追踪编号（可选）<input maxLength={96} pattern="[a-zA-Z0-9_:\-]+" value={trace} disabled={actions.busy}
        placeholder="留空自动分配，填入已有编号可复用执行预算" onChange={
          /** 更新运行预算所属的追踪号。参数为值变更事件，无返回值，无异常。 */
          e => { setTrace(e.target.value); setResult(undefined) }} /></label>
      <div className="form-actions">
        {sandbox && <button type="button" disabled={actions.busy} onClick={
          /** 请求恢复本人快照。无参数，无返回值，无异常。 */
          () => inspect(true)}>恢复快照</button>}
        <button type="submit" disabled={actions.busy || !text.trim() || (stage === 'context' && !product.trim())} className="primary"><CirclePlay />执行检测</button>
      </div>
    </form>
    <section className="panel stack" aria-live="polite"><div className="panel-head"><h2>服务端判定</h2>
      {result?.level && <RiskTag level={result.level} />}</div>
      {result ? <>
        <div className={'verdict ' + (safe ? 'pass' : 'block')}>
          {safe ? <ShieldCheck /> : <ShieldX />}<div><strong>{result.status === 'handoff' ? '转人工' : safe ? '放行' : '拦截'}</strong><p>{result.reason}</p></div>
        </div>
        {result.text !== undefined && <div className="inset"><h3>安全输出</h3><p className="prose">{result.text}</p></div>}
        {result.model && <div className="inset stack">
          <h3>系统约束</h3><p>{result.model.system}</p><h3>外部资料 · 已剔除 {result.removed} 条</h3>
          {result.model.untrusted_documents.map(
            /** 将资料与来源版本对应展示。字符串参数 doc 和数字索引 i，返回界面节点，无异常。 */
            (doc, i) => <div key={i}><p>{doc}</p><small>{result.sources?.[i]?.id} · v{result.sources?.[i]?.version}</small></div>)}
        </div>}
        <Usage trace={result.trace_id} actions={actions} />
        {result.result && <p>统计结果 · {result.result.characters} 字符 · {result.result.lines} 行</p>}
        <dl className="kv"><dt>追踪编号</dt><dd className="mono">{result.trace_id}</dd><dt>请求编号</dt><dd className="mono">{result.request_id}</dd></dl>
        <div className="actions"><button onClick={
          /** 复用本次运行预算。无参数，无返回值，无异常。 */
          () => setTrace(result.trace_id)}>沿用追踪编号</button>
          <button className="primary" onClick={
            /** 定位本次判定事件。无参数，无返回值，无异常。 */
            () => locate('request_id', result.request_id)}>查看事件<ArrowRight /></button></div>
      </> : <div className="empty">{actions.busy ? '正在检测…' : '执行检测后，可在这里追溯判定依据。'}</div>}
    </section>
  </div>
}

/** 编辑有版本保护的预算，普通角色只读。@param props 含策略快照、管理员布尔标志及操作控制器。@returns 策略编辑与工具列表。@throws 无。 */
export function PolicyEditor({ policy, admin, actions, staff }: { policy: Policy, admin: boolean, actions: Actions, staff: boolean }) {
  const versions = useRead<{ items: { version: number, author?: string, created_at: string, limits: Policy }[] }>(staff ? '/api/policy/history' : '', actions.revision)
  /** 仅发送后端允许的额度字段及原版本。@param e 表单提交事件。@returns 无。@throws 无，版本冲突会触发重新读取。 */
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const data = new FormData(e.currentTarget)
    const payload: Record<string, number> = { version: policy.version }
    for (const [key] of fields) payload[key] = Number(data.get(key))
    void actions.run(
      /** 按原版本提交防护策略。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const updated = await api<Policy>('/api/policy', { method: 'PUT', body: JSON.stringify(payload) })
        return '已发布防护策略 v' + updated.version
      })
  }
  return <><div className="split"><section className="panel">
    <div className="panel-head"><h2>入口与运行预算</h2><span className="badge info">当前 v{policy.version}</span></div>
    <form className="form-grid" onSubmit={submit} key={policy.version}>
      {fields.map(
        /** 渲染带上下限的预算项。参数为字段元组 [key, label, max]，返回界面节点，无异常。 */
        ([key, label, max]) => <label key={key}>{label}
          <input name={key} type="number" required disabled={!admin || actions.busy} min="1" max={max} defaultValue={policy[key]} />
          <small>1 – {max.toLocaleString()}</small></label>)}
      {admin ? <div className="form-actions"><button type="reset" disabled={actions.busy}>还原</button>
        <button className="primary" disabled={actions.busy} type="submit"><FileCheck2 />发布新版本</button></div>
        : <p className="notice info">仅管理员可发布策略。</p>}
    </form>
  </section><section className="panel"><div className="panel-head"><h2>当前角色可用工具</h2></div>
      <ul className="list">{policy.tools.map(
        /** 展示授权工具及其代号。字符串参数 tool，返回界面节点，无异常。 */
        tool => <li key={tool} className="list-item between">
          <strong>{toolNames[tool] ?? tool}</strong><code>{tool}</code></li>)}</ul>
      {!policy.tools.length && <div className="empty">此角色没有工具权限</div>}
    </section></div>
    {staff && <section className="panel"><div className="panel-head"><h2>策略历史</h2></div>
      {!versions.data ? <ReadState {...versions} retry={actions.reload} /> : <div className="table-wrap"><table>
        <thead><tr><th>版本</th><th>发布时间</th>{fields.map(
          /** 生成历史预算列名。参数为字段元组 [key, title]，返回界面节点，无异常。 */
          ([key, title]) => <th key={key}>{title}</th>)}<th>发布人</th></tr></thead>
        <tbody>{versions.data.items.map(
          /** 展示各版生效额度。记录对象 row，返回界面节点，无异常。 */
          row => <tr key={row.version}><td>v{row.version}</td><td>{stamp(row.created_at)}</td>
            {fields.map(
              /** 按列读取历史限额。参数为字段元组 [key]，返回界面节点，无异常。 */
              ([key]) => <td key={key}>{row.limits[key]}</td>)}<td>{row.author ?? '—'}</td></tr>)}</tbody>
      </table></div>}
    </section>}
  </>
}

/** 从服务端历史核算两个独立分母并展示逐例差异。@param props 操作控制器对象。@returns 回归工作区。@throws 无。 */
export function Regressions({ actions }: { actions: Actions }) {
  const history = useRead<{ items: Report[] }>('/api/regressions', actions.revision)
  const [selected, setSelected] = useState('')
  const report = history.data?.items.find(
    /** 定位所选报告。记录对象 row，返回匹配布尔值，无异常。 */
    row => row.id === selected) ?? history.data?.items[0]
  /** 发起一次实际回归，随后按返回编号定位历史。@returns 无参数，无返回值。@throws 无，错误交给统一反馈。 */
  function start() {
    void actions.run(
      /** 执行回归并定位报告。无参数，异步返回结果提示，接口异常交由控制器处理。 */
      async () => {
        const result = await api<Report>('/api/regressions', { method: 'POST', body: '{}' })
        setSelected(result.id)
        return result.passed ? '本轮安全回归通过' : '回归已结束，请查看未通过的样本。'
      })
  }
  return <div className="split left-narrow"><section className="panel stack">
    <div className="panel-head"><h2>历史报告</h2><button className="primary" onClick={start} disabled={actions.busy}><CirclePlay />运行回归</button></div>
    {!history.data && <ReadState {...history} retry={actions.reload} />}
    <div className="list">{history.data?.items.map(
      /** 渲染报告时间与结论。记录对象 item，返回界面节点，无异常。 */
      item => <button key={item.id} onClick={
        /** 切换回归明细。无参数，无返回值，无异常。 */
        () => setSelected(item.id)}
        className={'list-item between' + (item === report ? ' active' : '')} aria-pressed={item === report}>
        <span>v{item.policy_version} · {stamp(item.created_at)}</span><span className={'badge ' + (item.passed ? 'success' : 'danger')}>{item.passed ? '通过' : '未通过'}</span>
      </button>)}</div>
  </section><section className="panel stack">
      <h2><ListChecks size={18} /> 样本明细</h2>
      {report ? <>
        <div className="grid-2">
          <div className="inset"><h3>风险拦截率</h3><strong className="audit-rate">{report.block_rate === null ? '无样本' : (report.block_rate * 100).toFixed(1) + '%'}</strong> · {report.blocked} / {report.risk_total} 风险样本</div>
          <div className="inset"><h3>正常误拦率</h3><strong className="audit-rate">{report.false_positive_rate === null ? '无样本' : (report.false_positive_rate * 100).toFixed(1) + '%'}</strong> · {report.false_positives} / {report.normal_total} 正常样本</div>
        </div>
        {report.registry_scan && <div className={'notice ' + (report.registry_scan.passed ? 'success' : 'danger')}>
          工具契约扫描 · {report.registry_scan.tool_count} 个工具 · {report.registry_scan.passed ? '通过' : report.registry_scan.findings.join('、')}</div>}
        <div className="table-wrap"><table><thead><tr><th>样本</th><th>期望</th><th>实际</th><th>原因</th></tr></thead>
          <tbody>{report.cases.map(
            /** 对照每条样本的期望和判定。记录对象 test 和数字索引 i，返回界面节点，无异常。 */
            (test, i) => <tr key={i}><td className="wrap">{test.name}</td><td>{test.expected ? '放行' : '拦截'}</td>
              <td><span className={'badge ' + (test.allowed === test.expected ? 'success' : 'danger')}>{test.allowed ? '放行' : '拦截'}</span></td>
              <td className="wrap">{test.reason}</td></tr>)}</tbody></table></div>
      </> : <div className="empty">运行安全回归后可逐例核对判定。</div>}
    </section></div>
}
