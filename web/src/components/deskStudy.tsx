import type { CSSProperties, ReactNode } from 'react';
import type { Interaction, Petition } from '../types';
import { FailureRow } from './failureRow';
import { PetitionDocument, petitionKicker } from './petitionDocument';
import { SettlementGazettePanel, type SettlementGazette } from './gazetteDocument';

const MAP_FRAME: CSSProperties = { position: 'absolute', left: '22%', top: '16.8%', width: '59.2%', height: '53.4%' };
const SCROLL_FRAME: CSSProperties = { position: 'absolute', left: '8.8%', top: '17%', width: '7.6%', height: '46%' };

const CMD = {
  奏疏: { image: '奏疏', box: { left: '8.0%', top: '74.0%', width: '14%', height: '20%' }, text: { left: '15.0%', top: '94.6%' } },
  邸报: { image: '邸报', box: { left: '26.2%', top: '74.5%', width: '14%', height: '20%' }, text: { left: '33.2%', top: '94.6%' } },
  史册: { image: '史册', box: { left: '57.5%', top: '74.5%', width: '14%', height: '20%' }, text: { left: '64.5%', top: '94.6%' } },
  过月: { image: '拟诏', box: { left: '76.5%', top: '76.5%', width: '11.5%', height: '18%' }, text: { left: '85.0%', top: '94.6%' } },
} as const;

type ReadingProps = {
  plaqueOnly: true;
  year: number;
  month: number;
  gazette: SettlementGazette;
};

type DeskProps = {
  plaqueOnly?: false;
  year: number;
  month: number;
  audienceDisabled: boolean;
  monthDisabled: boolean;
  rosterOpen: boolean;
  petitionCount: number;
  gazetteDisabled: boolean;
  unhandledMonthly: { entity_id: string }[];
  nightUnhandled: boolean;
  failure: Interaction | null;
  reported: Interaction | null;
  retryDisabled: boolean;
  streamError: string;
  error: string;
  drawerOpen: boolean;
  petitions: Petition[];
  returned: { petition: Petition; awaiting_drafter: boolean }[];
  choosing: Set<string>;
  menuOpen: boolean;
  petitionsOpen: boolean;
  drawer: ReactNode;
  closed?: boolean;
  yearTag?: boolean;
  waitingStatus?: boolean;
  rescripts?: Petition[];
  gazette?: SettlementGazette | null;
  onOpenAudience: () => void;
  onToggleRoster: () => void;
  onOpenGazette: () => void;
  onToggleHistory: () => void;
  onMonth: () => void;
  onTogglePetitions: () => void;
  onRetry: () => void;
  onChoose: (petition: string, option: number) => void;
  onClose: () => void;
  onToggleMenu: () => void;
  onSettings: () => void;
  onMainMenu: () => void;
  onOrders: () => void;
};

export function DeskStudy(props: ReadingProps | DeskProps) {
  if (props.plaqueOnly) return <PlaqueStage {...props} />;
  return <DeskStage {...props} />;
}

function PlaqueStage(props: ReadingProps) {
  return <main className="game-shell">
    <div className="hud2-stage">
      <img className="hud2-bg" src="/bg_hud_night_concept2.png" alt="" />
      <DatePlaque year={props.year} month={props.month} />
    </div>
    <SettlementGazettePanel {...props.gazette} />
  </main>;
}

function DeskStage(props: DeskProps) {
  const petitionSub = props.petitionCount > 0 ? `${props.petitionCount} 件待览` : undefined;
  const rescripts = props.rescripts ?? [];
  return <main className="game-shell">
    <div className="hud2-stage">
      <img className="hud2-bg" src="/bg_hud_night_concept2.png" alt="" />
      <TerrainFrame />
      <UnhandledScroll monthly={props.unhandledMonthly} nightUnhandled={props.nightUnhandled} />
      <DatePlaque year={props.year} month={props.month} yearTag={props.yearTag} />
      <button type="button" className="hud2-menu-btn" title="游戏菜单" aria-label="游戏菜单" onClick={props.onToggleMenu}>
        <span className="hud2-val">菜单</span>
      </button>
      <WoodPlaque label="政" top="19.3%" disabled={props.audienceDisabled} closed={props.closed} onClick={props.onOpenAudience} />
      <WoodPlaque label="吏" top="27.5%" active={props.rosterOpen} onClick={props.onToggleRoster} />
      <DeskCommand spec={CMD.奏疏} caption="奏疏" sub={petitionSub} badge={props.petitionCount} onClick={props.onTogglePetitions} />
      <DeskCommand spec={CMD.邸报} caption="邸报" sub="上月抄报" disabled={props.gazetteDisabled} onClick={props.onOpenGazette} />
      <DeskCommand spec={CMD.史册} caption="史册" sub="历代奏报/诏书" onClick={props.onToggleHistory} />
      <DeskCommand spec={CMD.过月} caption="过月" sub="成案并过月" disabled={props.monthDisabled} closed={props.closed} onClick={props.onMonth} />
      {props.waitingStatus ? <WaitingSlip /> : null}
      <div className="hud2-sysslot">
        {props.failure && <FailureRow item={props.failure} retryable disabled={props.retryDisabled} onRetry={props.onRetry} form="p-sysline" />}
        {props.reported && <FailureRow item={props.reported} retryable={false} disabled={false} onRetry={props.onRetry} form="p-sysline" />}
        <StageErrors streamError={props.streamError} error={props.error} hidden={props.drawerOpen || rescripts.length > 0} />
      </div>
    </div>
    {props.gazette ? <SettlementGazettePanel {...props.gazette} /> : null}
    {rescripts.length > 0 ? <DecisionPage
      year={props.year} month={props.month} petitions={rescripts} choosing={props.choosing}
      streamError={props.streamError} error={props.error} onChoose={props.onChoose} /> : null}
    {props.drawer}
    {props.menuOpen && <DeskMenu onSettings={props.onSettings} onMainMenu={props.onMainMenu} onOrders={props.onOrders} onClose={props.onClose} />}
    {props.petitionsOpen && <PetitionsModal
      year={props.year} month={props.month} count={props.petitionCount}
      petitions={props.petitions} returned={props.returned} choosing={props.choosing}
      onChoose={props.onChoose} onClose={props.onClose} />}
  </main>;
}

function DecisionPage(props: {
  year: number;
  month: number;
  petitions: Petition[];
  choosing: Set<string>;
  streamError: string;
  error: string;
  onChoose: (petition: string, option: number) => void;
}) {
  const kicker = petitionKicker(props.year, props.month, true);
  return <section className="decision-page" role="dialog" aria-modal="true" aria-label="奏疏批红">
    <StageErrors streamError={props.streamError} error={props.error} hidden={false} />
    {props.petitions.map(petition => <PetitionDocument
      key={petition.id} kicker={kicker} title="奏疏批红" petition={petition}
      choosing={props.choosing.has(petition.id)} onChoose={option => props.onChoose(petition.id, option)} />)}
  </section>;
}

function DatePlaque(props: { year: number; month: number; yearTag?: boolean }) {
  return <div className="hud2-slot hud2-year" style={{ left: '25.0%', top: '8.1%' }}>
    <span className="hud2-block">
      <span className="hud2-lab">大明</span>
      <span className="hud2-val">{props.year} 年 {props.month} 月{props.yearTag ? <span className="p-year-tag">核账期</span> : null}</span>
    </span>
  </div>;
}

function WaitingSlip() {
  return <div className="wang-settlement-slip">
    <span className="wang-settlement-slip-body" role="status">史官正在记录。户部正在拨款。内阁正在票拟。</span>
  </div>;
}

function WoodPlaque(props: { label: string; top: string; active?: boolean; disabled?: boolean; closed?: boolean; onClick: () => void }) {
  const active = props.active ? ' active' : '';
  const closed = props.closed ? ' settlement-closed' : '';
  return <button type="button" className={`hud2-slot hud2-nav${active}${closed}`} style={{ left: '90.4%', top: props.top }}
    disabled={props.disabled} onClick={props.onClick}>{props.label}</button>;
}

function DeskCommand(props: {
  spec: { image: string; box: CSSProperties; text: CSSProperties };
  caption: string;
  sub?: string;
  badge?: number;
  disabled?: boolean;
  closed?: boolean;
  onClick: () => void;
}) {
  const name = props.sub ? `${props.caption}：${props.sub}` : props.caption;
  const closed = props.closed ? ' settlement-closed' : '';
  return <>
    <button type="button" className={`hud2-cmd${closed}`} style={props.spec.box} disabled={props.disabled} onClick={props.onClick} aria-label={name}>
      <img className="hud2-cmd-img" src={`/ui/exact/cmd/${props.spec.image}.png`} alt="" />
      {props.badge ? <span className="hud2-cmd-badge">{props.badge}</span> : null}
    </button>
    <button type="button" className={`hud2-slot hud2-cmd-caption${closed}`} style={props.spec.text} disabled={props.disabled} onClick={props.onClick} aria-label={name}>
      <b>{props.caption}</b>{props.sub ? <small>{props.sub}</small> : null}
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

function UnhandledScroll(props: { monthly: { entity_id: string }[]; nightUnhandled: boolean }) {
  if (!props.monthly.length && !props.nightUnhandled) return null;
  return <div className="hud2-issue-quad" style={SCROLL_FRAME}>
    <aside className="situation-panel">
      <div className="situation-list">
        {props.monthly.map(item => <div key={item.entity_id} className="situation-row" role="status">
          <div className="situation-row-head"><span className="situation-name">本月接不住</span></div>
        </div>)}
        {props.nightUnhandled && <div className="situation-row">
          <div className="situation-row-head"><span className="situation-name">接不住</span></div>
        </div>}
      </div>
    </aside>
  </div>;
}

function StageErrors(props: { streamError: string; error: string; hidden: boolean }) {
  if (props.hidden || (!props.streamError && !props.error)) return null;
  return <>
    {props.streamError ? <div className="p-sysline" role="alert">{props.streamError}</div> : null}
    {props.error ? <div className="p-sysline" role="alert">{props.error}</div> : null}
  </>;
}

function DeskMenu(props: { onSettings: () => void; onMainMenu: () => void; onOrders: () => void; onClose: () => void }) {
  return <section className="center-layer" role="dialog" aria-modal="true" aria-label="游戏菜单">
    <div className="center-scrim" onClick={props.onClose} />
    <div className="center-modal">
      <header className="center-modal-header">
        <h1>游戏菜单</h1>
        <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
      </header>
      <div className="game-menu">
        <div className="menu-row"><button type="button" className="menu-btn" onClick={props.onSettings}>设置</button></div>
        <div className="menu-row"><button type="button" className="menu-btn" onClick={props.onMainMenu}>回主菜单</button></div>
        <div className="menu-row"><button type="button" className="menu-btn" onClick={props.onOrders}>案头</button></div>
      </div>
    </div>
  </section>;
}

function PetitionsModal(props: {
  year: number;
  month: number;
  count: number;
  petitions: Petition[];
  returned: { petition: Petition; awaiting_drafter: boolean }[];
  choosing: Set<string>;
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
        {props.petitions.map(petition => <PetitionDocument
          key={petition.id} kicker={kicker} title="奏疏批红" petition={petition}
          choosing={props.choosing.has(petition.id)} onChoose={option => props.onChoose(petition.id, option)} />)}
        {props.returned.map(({ petition, awaiting_drafter }) => <PetitionDocument
          key={petition.id} kicker={kicker} title="待改票" petition={petition} returned
          status={awaiting_drafter ? '无人改票，待补任后再呈' : '已发回，待改票再呈'} />)}
      </article>
    </div>
  </section>;
}
