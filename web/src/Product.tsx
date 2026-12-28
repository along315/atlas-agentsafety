import { Fragment, useState } from 'react'
import {
  BadgeCheck, BellRing, Headset, ChevronRight, ClipboardCheck, Fingerprint, Layers3, LogOut, Menu,
  RefreshCw, ScanLine, Settings2, ShieldCheck, Store, Wrench, X,
} from 'lucide-react'
import { logout, type User } from './api'
import { PRODUCT_ID, PRODUCT_TITLE } from './config'
import { Feedback, ReadState, roles, useActions, useMenu, useRead } from './AuditControls'
import { Alerts, EventExplorer, type Locate, type Target } from './EventExplorer'
import { Inspection, PolicyEditor, Regressions, type Policy } from './Inspection'
import { BusinessPanel, type Business } from './Business'
import { Refunds } from './Refunds'
import { ResponseQueue } from './ResponseQueue'
import { ToolCheck } from './ToolCheck'
import './atlas.css'
import './product.css'

const entries = {
  events: ['审计事件', Fingerprint, '按追踪或请求编号，复核访问决策与命中规则。'],
  alerts: ['去重告警', BellRing, '查看同一天重复触发的风险，定位最近一次追踪。'],
  refunds: ['退款审批', ClipboardCheck, '核对支付快照，复核退款申请与渠道回执。'],
  tickets: ['人工处置', Headset, '查看风险工单，按追踪编号核对处置记录。'],
  checks: ['安全检测', ScanLine, '向当前策略提交合成样本，检查输入、输出与隔离执行。'],
  tools: ['工具核验', Wrench, '使用当前身份验证业务卡片与 MCP 调用范围。'],
  policy: ['防护策略', Settings2, '检查入口频率、单次追踪预算及角色工具权限。'],
  regression: ['安全回归', BadgeCheck, '按策略版本对照风险样本和正常样本的判定。'],
} as const
type Page = keyof typeof entries
const groups: [string, Page[]][] = [['审计与处置', ['events', 'alerts', 'refunds', 'tickets']], ['防护与验证', ['checks', 'tools', 'policy', 'regression']]]
const initial: Target = { field: 'trace_id', value: '' }

/** 提供带身份边界和窄屏导航的安全审计工作区。@param props 已认证的 User 对象。@returns 安全产品根节点。@throws 无。 */
export default function Product({ user }: { user: User }) {
  const [page, setPage] = useState<Page>('events')
  const [target, setTarget] = useState(initial)
  const menu = useMenu()
  const actions = useActions()
  const policy = useRead<Policy>('/api/policy', actions.revision)
  const business = useRead<Business>(['tools', 'refunds', 'checks'].includes(page) ? '/api/business' : '', actions.revision)
  const channel = business.data
  const staff = ['admin', 'operator', 'reviewer'].includes(user.role)
  const [title, , caption] = entries[page]
  /** 切换视图并回收窄屏焦点。@param next 目标页面枚举。@returns 无。@throws 无。 */
  function go(next: Page) {
    if (menu.open) menu.close()
    actions.clear()
    setTarget(initial)
    setPage(next)
    window.scrollTo(0, 0)
  }
  /** 指定一组精确查询参数并返回事件页。@param field 编号字段枚举。@param value 编号字符串。@returns 无。@throws 无。 */
  const locate: Locate = (field, value) => {
    go('events')
    setTarget({ field, value })
  }
  return <div data-product={PRODUCT_ID} className={menu.open ? 'app nav-open' : 'app'}>
    <aside className="sidebar" id="nav" ref={menu.nav}>
      <div className="brand"><span className="brand-mark"><Layers3 /></span>Atlas
        {menu.open && <button className="icon-btn" aria-label="关闭菜单" onClick={menu.close}><X /></button>}</div>
      <div className="product"><ShieldCheck /><strong>{PRODUCT_TITLE}</strong></div>
      <nav className="nav" aria-label="产品导航">{groups.map(
        /** 渲染审计导航组。参数为字段元组 [group, pages]，返回界面节点，无异常。 */
        ([group, pages]) => <Fragment key={group}>
          <div className="nav-label">{group}</div>
          {pages.map(
            /** 过滤权限并渲染菜单项。字符串参数 key，返回界面节点，无异常。 */
            key => {
              if (!staff && ['refunds', 'alerts', 'regression', 'tickets'].includes(key)) return null
              const [label, Icon] = entries[key]
              return <button key={key} className="nav-item" disabled={actions.busy} aria-current={key === page ? 'page' : undefined}
                onClick={
                  /** 进入选中模块。无参数，无返回值，无异常。 */
                  () => go(key)}><Icon />{label}</button>
            })}
        </Fragment>)}</nav>
      <div className="sidebar-footer"><span className="avatar">{user.name.slice(0, 1)}</span>
        <div>{user.name}<small>{roles[user.role] ?? user.role}</small></div>
        <button className="icon-btn" aria-label="退出登录" title="退出登录" onClick={logout}><LogOut /></button></div>
    </aside>
    {menu.open && <button className="backdrop" aria-label="收起导航" onClick={menu.close} />}
    <div className="workspace" inert={menu.open}>
      <header className="topbar">
        <button ref={menu.menu} className="icon-btn menu-toggle" aria-controls="nav" aria-expanded={menu.open} aria-label="菜单" onClick={
          /** 展开移动导航。无参数，无返回值，无异常。 */
          () => menu.setOpen(true)}><Menu /></button>
        <div className="breadcrumb"><span>{PRODUCT_TITLE}</span><ChevronRight /><strong>{title}</strong></div>
        <div className="top-actions">{policy.data && <span className="badge info">{policy.data.mode === 'local+opa' ? '本地 + OPA' : '本地策略'} v{policy.data.version}</span>}
          <span className="audit-store"><Store size={16} /> {user.shop_id}</span></div>
      </header>
      <main className="content">
        <div className="page-head"><div><h1>{title}</h1><p>{caption}</p></div>
          <div className="actions"><button disabled={actions.busy || policy.loading} onClick={actions.reload}><RefreshCw />刷新</button>
            {page === 'events' && <button className="primary" onClick={
              /** 从审计台打开检测。无参数，无返回值，无异常。 */
              () => go('checks')}><ScanLine />安全检测</button>}</div></div>
        <Feedback actions={actions} />
        {!policy.data && (policy.error || page === 'policy' || page === 'tools') && <ReadState {...policy} retry={actions.reload} />}
        {(page === 'tools' || page === 'refunds') && (channel
          ? <BusinessPanel business={channel} />
          : <ReadState {...business} retry={actions.reload} />)}
        {page === 'events' && <EventExplorer key={target.field + target.value} {...{ actions, locate, target }} />}
        {page === 'alerts' && <Alerts {...{ actions, locate }} />}
        {page === 'checks' && <Inspection {...{ actions, locate }} simulation={channel?.mode === 'simulation'} sandboxAllowed={staff || user.role === 'agent'} />}
        {page === 'tickets' && <ResponseQueue {...{ actions, locate }} />}
        {page === 'refunds' && channel && channel.mode !== 'disabled' && <Refunds key={channel.mode + channel.provider} {...{ actions, locate, user }} business={channel} refreshing={business.loading} />}
        {page === 'tools' && policy.data && channel && channel.mode !== 'disabled' && <ToolCheck key={channel.mode + channel.provider + policy.data.tools.join()} {...{ actions, locate }} business={channel} refreshing={business.loading || policy.loading} policy={policy.data} />}
        {page === 'policy' && policy.data && <PolicyEditor staff={staff} actions={actions} policy={policy.data} admin={user.role === 'admin'} />}
        {page === 'regression' && <Regressions actions={actions} />}
      </main>
    </div>
  </div>
}
