import type { CSSProperties, ReactNode } from 'react';
import type { Era, Snapshot, Treasury, TreasuryDetail } from '../types';
import { AskButton, type AskWang, formatMingDate, formatTaels, treasuryDisplay, type DeskTarget } from './deskDocument';

const MAP_FRAME: CSSProperties = { position: 'absolute', left: '22%', top: '16.8%', width: '59.2%', height: '53.4%' };
const SCROLL_FRAME: CSSProperties = { position: 'absolute', left: '8.8%', top: '17%', width: '7.6%', height: '46%' };

const CMD = {
  奏疏: { image: '奏疏', box: { left: '8.0%', top: '74.0%', width: '14%', height: '20%' }, text: { left: '15.0%', top: '94.6%' } },
  史册: { image: '史册', box: { left: '57.5%', top: '74.5%', width: '14%', height: '20%' }, text: { left: '64.5%', top: '94.6%' } },
  过月: { image: '拟诏', box: { left: '76.5%', top: '76.5%', width: '11.5%', height: '18%' }, text: { left: '85.0%', top: '94.6%' } },
} as const;

export interface Situation {
  kind: 'matter' | 'echo';
  id: string;
  name: string;
  target?: DeskTarget;
  note?: string;
}

interface SituationProps {
  situations: Situation[];
  nightUnhandled: boolean;
  onJump: (target: DeskTarget) => void;
}

export function DeskFurniture(props: SituationProps & {
  treasury: NonNullable<Snapshot['game']>['treasury'];
  committed: Record<Treasury, number>;
  detail: TreasuryDetail | null;
  waitingNote: string;
  eras: Era[];
  year: number;
  month: number;
  settling: boolean;
  deskClosed: boolean;
  audienceDisabled: boolean;
  onAskWang?: AskWang;
  rosterOpen: boolean;
  petitionCount: number;
  monthDisabled: boolean;
  onToggleMenu: () => void;
  onOpenAudience: () => void;
  onToggleRoster: () => void;
  onTogglePetitions: () => void;
  onToggleHistory: () => void;
  onMonth: () => void;
}) {
  const date = formatMingDate(props.eras, props.year, props.month, 20);
  const ledgerProps = {
    date: formatMingDate(props.eras, props.year, props.month), detail: props.detail,
    onAskWang: props.settling || props.audienceDisabled ? undefined : props.onAskWang,
  };
  const hint = props.deskClosed ? undefined : '请先批毕案头奏疏';
  const ready = props.deskClosed && !props.settling;
  return <>
    <img className="hud2-bg" src="/bg_hud_night_concept2.png" alt="" />
    <TerrainFrame />
    <SituationScroll situations={props.situations} nightUnhandled={props.nightUnhandled} onJump={props.onJump} />
    <TopPlaque left="25.0%" label={<>大明 {props.settling && <span className="p-year-tag">核账</span>}</>}
      title={`${props.year} 年 ${props.month} 月（${date}）`}>
      {date}
    </TopPlaque>
    <TreasuryPlaque left="38.1%" account="国库" committed={props.committed.国库} {...ledgerProps} title="太仓账面存银（户部国库：起运与盐商税 − 边镇军饷、京运补、京官俸禄与营缮；各省宗禄与外官俸禄由本省存留支给）" amount={props.treasury?.国库} />
    <TreasuryPlaque left="50.9%" account="内库" committed={props.committed.内库} {...ledgerProps} title="内库账面存银（内承运库：皇庄、织造与矿税 − 宫廷与内廷用度）" amount={props.treasury?.内库} />
    <MenuButton onClick={props.onToggleMenu} />
    <WoodPlaque label="召对" title="召对：传召臣工面议" waitingNote={props.waitingNote}
      ready={!props.audienceDisabled} top="20.1%" disabled={props.audienceDisabled} onClick={props.onOpenAudience} />
    <WoodPlaque label="名册" title="名册：查看朝野人物" top="28.3%" active={props.rosterOpen} onClick={props.onToggleRoster} />
    <DeskCommand spec={CMD.奏疏} caption="奏疏" sub={`${props.petitionCount} 案待览`} badge={props.petitionCount} onClick={props.onTogglePetitions} />
    <DeskCommand spec={CMD.史册} caption="史册" sub="召对起居录" onClick={props.onToggleHistory} />
    <DeskCommand spec={CMD.过月} caption="过月" title={hint} ready={ready} sub="成案并过月" disabled={props.monthDisabled} closed={!props.deskClosed} onClick={props.onMonth} />
  </>;
}

// The old close buttons drew lucide's X: a thin round-capped cross at the given size.
export function CloseMark(props: { size: number }) {
  return <svg width={props.size} height={props.size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M18 6 6 18M6 6l12 12" />
  </svg>;
}

function MenuButton(props: { onClick: () => void }) {
  return <button type="button" className="hud2-menu-btn" title="游戏菜单" aria-label="游戏菜单" onClick={props.onClick}>
    <span className="hud2-val">菜单</span>
  </button>;
}

function TreasuryPlaque(props: {
  date: string; onAskWang?: AskWang;
  left: string; account: Treasury; title: string; amount?: number; committed: number; detail: TreasuryDetail | null;
}) {
  const { amount, account, detail, committed } = props;
  if (typeof amount !== 'number' || !Number.isFinite(amount)) return null;
  const { label, className, summary } = treasuryDisplay(account, amount, committed);
  const id = `ledger-${account}`;
  const ledger = detail?.[account];
  const groups = ledger ? [ledgerGroup('收入', ledger.income), ledgerGroup('支出', ledger.expense)] : [];
  if (ledger?.unpaid && Object.keys(ledger.unpaid).length) groups.push(ledgerGroup('本月欠发', ledger.unpaid));
  const header = props.date + ' · 单位 万两';
  const net = ledger && (ledger.net > 0 ? '+' : '') + ledger.net.toFixed(2);
  return <>
    <TopPlaque left={props.left} label={label} title={summary ? `${props.title} · ${summary}` : props.title} target={id}>
      <span className={className}>{formatTaels(amount)}</span>
    </TopPlaque>
    <section id={id} popover="auto" className="hud2-ledger" aria-label={`${label}月结`}>
      <h2>{label}月结</h2>
      {summary && <p>{summary}</p>}
      {ledger ? <>
        <p>{header}</p>
        {groups.map(group => <dl key={group.title}>
          <dt>{group.title}</dt>
          {group.rows.map(row => <dd key={row.key}>{row.name}<span>{row.value}</span></dd>)}
        </dl>)}
        <strong>净变动 <span>{net}</span></strong>
        <AskButton onAskWang={props.onAskWang} label={label + '月结明细'} excerpt={() => [
          header, ...groups.map(group => group.title + '：' + group.rows.map(row => row.name + row.value).join('、')),
          '净变动 ' + net,
        ].join('\n')} />
      </> : <p>开局首月，尚未月结。</p>}
    </section>
  </>;
}

const ledgerLabels: Record<string, string> = { 建筑产出: '官业杂入', 建筑维护: '官署修缮' };

function ledgerGroup(title: string, items: Record<string, number>) {
  const rows = Object.entries(items).map(([key, amount]) => {
    const name = key.endsWith('_base') ? key.slice(0, -5) : key;
    return { key, name: ledgerLabels[name] ?? name, value: amount.toFixed(2) };
  });
  if (!rows.length) rows.push({ key: 'none', name: '无', value: '' });
  return { title, rows };
}

function TopPlaque(props: { left: string; label: ReactNode; title: string; children: ReactNode; target?: string }) {
  const style = { left: props.left, top: '8.1%' };
  const block = <span className="hud2-block">
    <span className="hud2-lab">{props.label}</span>
    <span className="hud2-val">{props.children}</span>
  </span>;
  return props.target
    ? <button type="button" popoverTarget={props.target} className="hud2-slot hud2-year hud2-treasury"
        style={style} title={props.title}>{block}</button>
    : <div className="hud2-slot hud2-year" style={style} title={props.title}>{block}</div>;
}

export function WaitingSlip() {
  return <div className="wang-settlement-slip">
    <span className="wang-settlement-slip-speaker">王承恩</span>
    <span className="wang-settlement-slip-body" role="status">史官正在记录。户部正在拨款。内阁正在票拟。</span>
  </div>;
}

function deskControlState(props: { closed?: boolean; ready?: boolean }) {
  return props.closed ? ' settlement-closed' : props.ready ? ' ready' : '';
}

function WoodPlaque(props: { label: string; title: string; top: string; waitingNote?: string; active?: boolean; disabled?: boolean; ready?: boolean; onClick: () => void }) {
  const title = props.waitingNote ? `${props.title}｜候见：${props.waitingNote}` : props.title;
  const active = props.active ? ' active' : '';
  const state = deskControlState(props);
  return <button type="button" className={`hud2-slot hud2-nav${active}${state}`} style={{ left: '90.4%', top: props.top }}
    title={title} aria-label={title} disabled={props.disabled} aria-disabled={props.disabled} onClick={props.onClick}>
    {props.label}
    {props.waitingNote && <span className="hud2-nav-badge" aria-hidden="true">候</span>}
  </button>;
}

function DeskCommand(props: {
  spec: { image: string; box: CSSProperties; text: CSSProperties };
  caption: string;
  sub: string;
  title?: string;
  badge?: number;
  disabled?: boolean;
  closed?: boolean;
  ready?: boolean;
  onClick: () => void;
}) {
  const name = `${props.caption}：${props.sub}`;
  const state = deskControlState(props);
  return <>
    <button type="button" className={`hud2-cmd${state}`} style={props.spec.box} disabled={props.disabled} onClick={props.onClick} title={props.title} aria-label={name}>
      <img className="hud2-cmd-img" src={`/ui/exact/cmd/${props.spec.image}.png`} alt="" />
      {props.badge ? <span className="hud2-cmd-badge">{props.badge}</span> : null}
    </button>
    <button type="button" className={`hud2-slot hud2-cmd-caption${state}`} style={props.spec.text} disabled={props.disabled} onClick={props.onClick} title={props.title} aria-label={name}>
      <b>{props.caption}</b><small>{props.sub}</small>
    </button>
  </>;
}

function TerrainFrame() {
  return <>
    <div className="hud2-map-quad" style={MAP_FRAME}>
      <div className="grand-map">
        <div className="map-strip">
          <div className="map-tile" style={{ transform: 'translate(-13.08%, -28.95%)', transformOrigin: '0 0' }}>
            <img className="map-terrain-image" src="/ming-1627-terrain-map.png" alt="" />
          </div>
        </div>
      </div>
    </div>
    <div className="hud2-map-grade-frame" style={MAP_FRAME}>
      <div className="hud2-map-grade" />
    </div>
  </>;
}

function SituationScroll(props: SituationProps) {
  return <div className="hud2-issue-quad" style={SCROLL_FRAME}>
    <aside className="situation-panel" aria-label="近期局势">
      <div className="situation-group">
        <div className="situation-group-title">近期局势</div>
        <div className="situation-list">
          {(['matter', 'echo'] as const).map(kind => {
            const items = props.situations.filter(item => item.kind === kind);
            return items.length > 0 && <section className="situation-list" key={kind}>
              <h3 className="situation-subtitle">{kind === 'matter' ? '待批' : '回音'}</h3>
              {items.map(item => <SituationRow key={item.id} item={item} onJump={props.onJump} />)}
            </section>;
          })}
          {props.nightUnhandled && <SituationRow item={{ id: 'night', name: '接不住', note: '召对记录' }} onJump={props.onJump} />}
        </div>
      </div>
    </aside>
  </div>;
}

function SituationRow({ item, onJump }: { item: Omit<Situation, 'kind'>; onJump: SituationProps['onJump'] }) {
  const { target, name, note } = item;
  const label = <span className="situation-row-head"><span className="situation-name" title={note || name}>{name}</span></span>;
  return target
    ? <button type="button" className="situation-row" onClick={() => onJump(target)}>{label}</button>
    : <div className="situation-row" title={note}>{label}</div>;
}

export function DeskMenu(props: {
  notice: ReactNode;
  onMainMenu: () => void;
  onClose: () => void;
  onSettings?: () => void;
  onOrders?: () => void;
}) {
  return <section className="center-layer" role="dialog" aria-modal="true" aria-label="游戏菜单">
    <div className="center-scrim" onClick={props.onClose} />
    <div className="center-modal">
      <header className="center-modal-header">
        <h1>游戏菜单</h1>
        <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}><CloseMark size={18} /></button>
      </header>
      {props.notice}
      <div className="game-menu">
        {props.onSettings && <div className="menu-row"><button type="button" className="menu-btn" onClick={props.onSettings}>设置</button></div>}
        <div className="menu-row"><button type="button" className="menu-btn" onClick={props.onMainMenu}>回主菜单</button></div>
        {props.onOrders && <div className="menu-row"><button type="button" className="menu-btn" onClick={props.onOrders}>案头</button></div>}
      </div>
    </div>
  </section>;
}
