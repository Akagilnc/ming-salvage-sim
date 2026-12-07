import type { CSSProperties, ReactNode } from 'react';
import type { Interaction, Petition } from '../types';
import { MarkdownText } from './markdownText';

const MAP_FRAME: CSSProperties = { position: 'absolute', left: '22%', top: '16.8%', width: '59.2%', height: '53.4%' };
const SCROLL_FRAME: CSSProperties = { position: 'absolute', left: '8.8%', top: '17%', width: '7.6%', height: '46%' };

const CMD = {
  奏疏: { image: '奏疏', box: { left: '8.0%', top: '74.0%', width: '14%', height: '20%' }, text: { left: '15.0%', top: '94.6%' } },
  邸报: { image: '邸报', box: { left: '26.2%', top: '74.5%', width: '14%', height: '20%' }, text: { left: '33.2%', top: '94.6%' } },
  史册: { image: '史册', box: { left: '57.5%', top: '74.5%', width: '14%', height: '20%' }, text: { left: '64.5%', top: '94.6%' } },
  过月: { image: '拟诏', box: { left: '76.5%', top: '76.5%', width: '11.5%', height: '18%' }, text: { left: '85.0%', top: '94.6%' } },
} as const;

export function DeskStudy(props: {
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
}) {
  const petitionSub = props.petitionCount > 0 ? `${props.petitionCount} 件待览` : undefined;
  return <main className="game-shell">
    <div className="hud2-stage">
      <img className="hud2-bg" src="/bg_hud_night_concept2.png" alt="" />
      <TerrainFrame />
      <UnhandledScroll monthly={props.unhandledMonthly} nightUnhandled={props.nightUnhandled} />
      <DatePlaque year={props.year} month={props.month} />
      <button type="button" className="hud2-menu-btn" title="游戏菜单" aria-label="游戏菜单" onClick={props.onToggleMenu}>
        <span className="hud2-val">菜单</span>
      </button>
      <WoodPlaque label="政" top="19.3%" disabled={props.audienceDisabled} onClick={props.onOpenAudience} />
      <WoodPlaque label="吏" top="27.5%" active={props.rosterOpen} onClick={props.onToggleRoster} />
      <DeskCommand spec={CMD.奏疏} caption="奏疏" sub={petitionSub} badge={props.petitionCount} onClick={props.onTogglePetitions} />
      <DeskCommand spec={CMD.邸报} caption="邸报" sub="上月抄报" disabled={props.gazetteDisabled} onClick={props.onOpenGazette} />
      <DeskCommand spec={CMD.史册} caption="史册" sub="历代奏报/诏书" onClick={props.onToggleHistory} />
      <DeskCommand spec={CMD.过月} caption="过月" sub="成案并过月" disabled={props.monthDisabled} onClick={props.onMonth} />
      <div className="hud2-sysslot">
        <FailureLine item={props.failure} retryable disabled={props.retryDisabled} onRetry={props.onRetry} />
        <FailureLine item={props.reported} retryable={false} disabled={false} onRetry={props.onRetry} />
        <StageErrors streamError={props.streamError} error={props.error} hidden={props.drawerOpen} />
      </div>
    </div>
    {props.drawer}
    {props.menuOpen && <DeskMenu onSettings={props.onSettings} onMainMenu={props.onMainMenu} onOrders={props.onOrders} onClose={props.onClose} />}
    {props.petitionsOpen && <PetitionsModal
      year={props.year} month={props.month} count={props.petitionCount}
      petitions={props.petitions} returned={props.returned} choosing={props.choosing}
      onChoose={props.onChoose} onClose={props.onClose} />}
  </main>;
}

function DatePlaque(props: { year: number; month: number }) {
  return <div className="hud2-slot hud2-year" style={{ left: '25.0%', top: '8.1%' }}>
    <span className="hud2-block">
      <span className="hud2-lab">大明</span>
      <span className="hud2-val">{props.year} 年 {props.month} 月</span>
    </span>
  </div>;
}

function WoodPlaque(props: { label: string; top: string; active?: boolean; disabled?: boolean; onClick: () => void }) {
  return <button type="button" className={`hud2-slot hud2-nav${props.active ? ' active' : ''}`} style={{ left: '90.4%', top: props.top }}
    disabled={props.disabled} onClick={props.onClick}>{props.label}</button>;
}

function DeskCommand(props: {
  spec: { image: string; box: CSSProperties; text: CSSProperties };
  caption: string;
  sub?: string;
  badge?: number;
  disabled?: boolean;
  onClick: () => void;
}) {
  const name = props.sub ? `${props.caption}：${props.sub}` : props.caption;
  return <>
    <button type="button" className="hud2-cmd" style={props.spec.box} disabled={props.disabled} onClick={props.onClick} aria-label={name}>
      <img className="hud2-cmd-img" src={`/ui/exact/cmd/${props.spec.image}.png`} alt="" />
      {props.badge ? <span className="hud2-cmd-badge">{props.badge}</span> : null}
    </button>
    <button type="button" className="hud2-slot hud2-cmd-caption" style={props.spec.text} disabled={props.disabled} onClick={props.onClick} aria-label={name}>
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

function FailureLine(props: { item: Interaction | null; retryable: boolean; disabled: boolean; onRetry: () => void }) {
  if (!props.item) return null;
  const item = props.item;
  return <div className="p-sysline" role="alert">
    <div>
      {props.retryable ? (item.payload.type === 'ModelConnectionError' ? '模型连接失败。' : '此处未能完成。') : '退朝前的末轮回话没有落下。'}{item.payload.message}{' '}
      {item.payload.log && <>错误记录：<code>{item.payload.log}</code>，请把它发给作者。</>}
    </div>
    {props.retryable && <button type="button" disabled={props.disabled} onClick={props.onRetry}>重试</button>}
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
        {props.petitions.map(petition => <PetitionArticle key={petition.id} petition={petition} choosing={props.choosing.has(petition.id)} onChoose={option => props.onChoose(petition.id, option)} />)}
        {props.returned.length > 0 && <h2>待改票</h2>}
        {props.returned.map(({ petition, awaiting_drafter }) => <ReturnedPetition key={petition.id} petition={petition} awaiting={awaiting_drafter} />)}
      </article>
    </div>
  </section>;
}

function PetitionArticle(props: { petition: Petition; choosing: boolean; onChoose: (option: number) => void }) {
  const petition = props.petition;
  return <article className="petition">
    <header>奏疏{petition.signer && <MarkdownText>{petition.signer}</MarkdownText>}</header>
    {petition.target && <MarkdownText>{`被劾人：${petition.target}`}</MarkdownText>}
    {petition.revision_of && <small>改票</small>}
    <MarkdownText>{petition.text}</MarkdownText>
    {petition.options.map((option, index) => <button type="button" disabled={props.choosing} key={index} onClick={() => props.onChoose(index)}><MarkdownText>{option}</MarkdownText></button>)}
  </article>;
}

function ReturnedPetition(props: { petition: Petition; awaiting: boolean }) {
  return <article className="petition">
    <header>待改票<MarkdownText>{props.petition.signer ?? ''}</MarkdownText></header>
    <MarkdownText>{props.petition.text}</MarkdownText>
    <small>{props.awaiting ? '无人改票，待补任后再呈' : '已发回，待改票再呈'}</small>
  </article>;
}
