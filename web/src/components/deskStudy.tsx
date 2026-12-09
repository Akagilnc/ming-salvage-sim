import type { CSSProperties, ReactNode } from 'react';
import type { Petition } from '../types';
import { PetitionChoiceList, PetitionDocument, petitionKicker } from './petitionDocument';

const MAP_FRAME: CSSProperties = { position: 'absolute', left: '22%', top: '16.8%', width: '59.2%', height: '53.4%' };
const SCROLL_FRAME: CSSProperties = { position: 'absolute', left: '8.8%', top: '17%', width: '7.6%', height: '46%' };

const CMD = {
  奏疏: { image: '奏疏', box: { left: '8.0%', top: '74.0%', width: '14%', height: '20%' }, text: { left: '15.0%', top: '94.6%' } },
  邸报: { image: '邸报', box: { left: '26.2%', top: '74.5%', width: '14%', height: '20%' }, text: { left: '33.2%', top: '94.6%' } },
  史册: { image: '史册', box: { left: '57.5%', top: '74.5%', width: '14%', height: '20%' }, text: { left: '64.5%', top: '94.6%' } },
  过月: { image: '拟诏', box: { left: '76.5%', top: '76.5%', width: '11.5%', height: '18%' }, text: { left: '85.0%', top: '94.6%' } },
} as const;

export function DeskFurniture(props: {
  year: number;
  month: number;
  yearTag: boolean;
  rescriptsPresent: boolean;
  affairs: { id: string; name: string }[];
  unhandledMonthly: { entity_id: string }[];
  nightUnhandled: boolean;
  audienceDisabled: boolean;
  rosterOpen: boolean;
  petitionCount: number;
  gazetteDisabled: boolean;
  monthDisabled: boolean;
  closed: boolean;
  onToggleMenu: () => void;
  onOpenAudience: () => void;
  onToggleRoster: () => void;
  onTogglePetitions: () => void;
  onOpenGazette: () => void;
  onToggleHistory: () => void;
  onMonth: () => void;
}) {
  return <>
    <img className="hud2-bg" src="/bg_hud_night_concept2.png" alt="" />
    <TerrainFrame />
    <SituationScroll affairs={props.affairs} monthly={props.unhandledMonthly} nightUnhandled={props.nightUnhandled} />
    <DatePlaque year={props.year} month={props.month} yearTag={props.yearTag} />
    {props.rescriptsPresent ? null : <MenuButton onClick={props.onToggleMenu} />}
    <WoodPlaque label="政" top="19.3%" disabled={props.audienceDisabled} closed={props.closed} onClick={props.onOpenAudience} />
    <WoodPlaque label="吏" top="27.5%" active={props.rosterOpen} onClick={props.onToggleRoster} />
    <DeskCommand spec={CMD.奏疏} caption="奏疏" sub={`${props.petitionCount} 件待览`} badge={props.petitionCount} onClick={props.onTogglePetitions} />
    <DeskCommand spec={CMD.邸报} caption="邸报" sub="上月抄报" disabled={props.gazetteDisabled} onClick={props.onOpenGazette} />
    <DeskCommand spec={CMD.史册} caption="史册" sub="历代奏报/诏书" onClick={props.onToggleHistory} />
    <DeskCommand spec={CMD.过月} caption="过月" sub="成案并过月" disabled={props.monthDisabled} closed={props.closed} onClick={props.onMonth} />
  </>;
}

export function ReadingFurniture(props: { year: number; month: number; onToggleMenu: () => void }) {
  return <>
    <img className="hud2-bg" src="/bg_hud_night_concept2.png" alt="" />
    <DatePlaque year={props.year} month={props.month} />
    <MenuButton onClick={props.onToggleMenu} />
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

export function DecisionPage(props: {
  year: number;
  month: number;
  petitions: Petition[];
  choosing: Set<string>;
  notice: ReactNode;
  onChoose: (petition: string, option: number) => void;
  onToggleMenu: () => void;
}) {
  const kicker = petitionKicker(props.year, props.month, true);
  // The page is the scroller. Keyed on the petition, the next one opens at its head.
  return <section key={props.petitions[0].id} className="decision-page" role="dialog" aria-modal="true" aria-label="奏疏批红">
    <MenuButton onClick={props.onToggleMenu} />
    {props.notice}
    {/* One petition at a time, as the mock and the old page show; a landed choice leaves the list and the next one follows. */}
    <PetitionChoiceList kicker={kicker} petitions={props.petitions.slice(0, 1)} choosing={props.choosing} onChoose={props.onChoose} />
  </section>;
}

function DatePlaque(props: { year: number; month: number; yearTag?: boolean }) {
  return <div className="hud2-slot hud2-year" style={{ left: '25.0%', top: '8.1%' }}>
    <span className="hud2-block">
      <span className="hud2-lab">大明{props.yearTag ? <span className="p-year-tag">核账</span> : null}</span>
      <span className="hud2-val">{props.year} 年 {props.month} 月</span>
    </span>
  </div>;
}

export function WaitingSlip() {
  return <div className="wang-settlement-slip">
    <span className="wang-settlement-slip-speaker">王承恩</span>
    <span className="wang-settlement-slip-body" role="status">史官正在记录。户部正在拨款。内阁正在票拟。</span>
  </div>;
}

function WoodPlaque(props: { label: string; top: string; active?: boolean; disabled?: boolean; closed?: boolean; onClick: () => void }) {
  const active = props.active ? ' active' : '';
  const closed = props.closed ? ' settlement-closed' : '';
  return <button type="button" className={`hud2-slot hud2-nav${active}${closed}`} style={{ left: '90.4%', top: props.top }}
    disabled={props.disabled} aria-disabled={props.disabled} onClick={props.onClick}>{props.label}</button>;
}

function DeskCommand(props: {
  spec: { image: string; box: CSSProperties; text: CSSProperties };
  caption: string;
  sub: string;
  badge?: number;
  disabled?: boolean;
  closed?: boolean;
  onClick: () => void;
}) {
  const name = `${props.caption}：${props.sub}`;
  const closed = props.closed ? ' settlement-closed' : '';
  return <>
    <button type="button" className={`hud2-cmd${closed}`} style={props.spec.box} disabled={props.disabled} onClick={props.onClick} aria-label={name}>
      <img className="hud2-cmd-img" src={`/ui/exact/cmd/${props.spec.image}.png`} alt="" />
      {props.badge ? <span className="hud2-cmd-badge">{props.badge}</span> : null}
    </button>
    <button type="button" className={`hud2-slot hud2-cmd-caption${closed}`} style={props.spec.text} disabled={props.disabled} onClick={props.onClick} aria-label={name}>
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

// ADR 0158 2026-12-09: affair names in birth order, no value bars; this month's unhandled rows follow.
function SituationScroll(props: { affairs: { id: string; name: string }[]; monthly: { entity_id: string }[]; nightUnhandled: boolean }) {
  return <div className="hud2-issue-quad" style={SCROLL_FRAME}>
    <aside className="situation-panel" aria-label="近期局势">
      <div className="situation-group">
        <div className="situation-group-title">近期局势</div>
        <div className="situation-list">
          {props.affairs.map(affair => <SituationRow key={affair.id} name={affair.name} />)}
          {props.monthly.map(item => <SituationRow key={item.entity_id} name="本月接不住" status />)}
          {props.nightUnhandled && <SituationRow name="接不住" />}
        </div>
      </div>
    </aside>
  </div>;
}

function SituationRow(props: { name: string; status?: boolean }) {
  return <div className="situation-row" role={props.status ? 'status' : undefined}>
    <div className="situation-row-head"><span className="situation-name">{props.name}</span></div>
  </div>;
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

export function PetitionsModal(props: {
  year: number;
  month: number;
  count: number;
  petitions: Petition[];
  returned: { petition: Petition; awaiting_drafter: boolean }[];
  choosing: Set<string>;
  notice: ReactNode;
  onChoose: (petition: string, option: number) => void;
  onClose: () => void;
}) {
  const kicker = petitionKicker(props.year, props.month, false);
  return <section className="fullscreen-layer" role="dialog" aria-modal="true" aria-label="奏疏">
    <div className="fullscreen-scrim" onClick={props.onClose} />
    <div className="fullscreen-modal modal-bg-state">
      <header className="modal-header">
        <div className="modal-title">
          <div>
            <h1>奏疏</h1>
            <span>{props.count} 件待览 · {props.year} 年 {props.month} 月</span>
          </div>
        </div>
        <div className="modal-header-actions">
          <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
        </div>
      </header>
      <article className="state-document modal-scroll" aria-label="奏疏列表">
        {props.notice}
        <PetitionChoiceList kicker={kicker} petitions={props.petitions} choosing={props.choosing} onChoose={props.onChoose} />
        {props.returned.map(({ petition, awaiting_drafter }) => <PetitionDocument
          key={petition.id} kicker={kicker} title="待改票" petition={petition} returned
          status={awaiting_drafter ? '无人改票，待补任后再呈' : '已发回，待改票再呈'} />)}
      </article>
    </div>
  </section>;
}
