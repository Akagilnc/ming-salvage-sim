import React, { type ReactNode } from 'react';
import type { Action, Entity, Night, Panel, Records, Snapshot } from '../types';
import { CloseMark } from './deskStudy';
import { SettingsForm } from './menuPage';
import { MarkdownText } from './markdownText';
import { ScrollMessages } from './scrollMessages';

export function panelTitle(panel: Panel): string | null {
  if (panel === 'roster') return '名册';
  if (panel === 'orders') return '旨意去向';
  if (panel === 'history') return '起居录';
  if (panel === 'settings') return '设置';
  return null;
}

// The old roster row shows the office alone.
export function officeLine(person: Entity): string {
  const appointments = (person.data.appointments ?? []) as { office: string; territory: string; role: string }[];
  return appointments.map(item => `${item.role === 'acting' ? '署' : ''}${item.territory}${item.office}`).join('、') || String(person.data.identity_description ?? '');
}

export function personLine(person: Entity): string {
  return [
    officeLine(person),
    String(person.data.location ?? ''),
    String(person.data.status ?? ''),
  ].filter(Boolean).join(' · ');
}

const BLOCKED_STATUS = new Set(['身故', '已故', '亡故', '下狱', '禁锢']);

function canSummon(person: Entity): boolean {
  const { location, transit_to, status } = person.data;
  const inCapital = !location || location === '京师';
  return inCapital && !transit_to && !BLOCKED_STATUS.has(String(status ?? ''));
}

function unavailableReason(person: Entity): string {
  const { transit_to, status, location } = person.data;
  if (transit_to) return '在途';
  return BLOCKED_STATUS.has(String(status ?? '')) ? String(status) : String(location ?? '不在京师');
}

function RosterList(props: {
  people: Entity[];
  hall: string[];
  audience: boolean;
  busy: boolean;
  alert: ReactNode;
  onSummon: (name: string) => void;
}) {
  const [query, setQuery] = React.useState('');
  const rows = props.people
    .map(person => ({
      person, line: officeLine(person), inHall: props.hall.includes(person.key), summonable: canSummon(person),
    }))
    .filter(({ person, line }) => !query || person.key.includes(query) || line.includes(query));
  const inCapital = rows.filter(r => r.inHall || r.summonable);
  const others = rows.filter(r => !r.inHall && !r.summonable);
  const grouped = inCapital.length > 0 && others.length > 0;
  const renderRow = ({ person, line, inHall, summonable }: typeof rows[number]) => <div key={person.id} className="right-drawer-row right-drawer-row-minister">
    <div className="right-drawer-minister-row">
      <div className="right-drawer-row-name"><MarkdownText>{person.key}</MarkdownText></div>
      <div className="right-drawer-minister-office"><MarkdownText>{line}</MarkdownText></div>
    </div>
    {props.audience && (inHall || !summonable
      ? <span className="roster-status-tag">{inHall ? '已在殿' : unavailableReason(person)}</span>
      : <button type="button" className="secondary-action" disabled={props.busy} onClick={() => props.onSummon(person.key)}>宣召</button>)}
  </div>;

  return <>
    <div className="right-drawer-search">
      <input className="right-drawer-search-input" placeholder="搜索姓名/职位…" value={query} onChange={event => setQuery(event.target.value)} />
    </div>
    {props.alert}
    <div className="right-drawer-list">
      {grouped && <div className="roster-group-title">在京可召</div>}
      {inCapital.map(renderRow)}
      {grouped && <div className="roster-group-title">京外及暂不可召</div>}
      {others.map(renderRow)}
      {query && !rows.length && <div className="empty-note">无匹配结果。</div>}
    </div>
  </>;
}

function DecreeList(props: { book: Records }) {
  return <>{props.book.entities.filter(entity => entity.kind === 'decree').map(entity => <div key={entity.id} className="right-drawer-row right-drawer-row-building">
    <div className="right-drawer-row-name"><MarkdownText>{String(entity.data.text)}</MarkdownText></div>
    <div className="right-drawer-row-meta"><MarkdownText>{`${String(entity.data.origin)} · ${String(entity.data.people)}`}</MarkdownText></div>
    {props.book.facts.filter(fact => fact.entity_id === entity.id && fact.kind === 'secret_report').map((fact, index) => <details key={index}>
      <summary>密报 · {String((fact.detail.date as { year: number; month: number }).year)} 年 {String((fact.detail.date as { year: number; month: number }).month)} 月</summary>
      <MarkdownText>{String(fact.detail.text)}</MarkdownText>
    </details>)}
  </div>)}</>;
}

function HistoryList(props: { book: Records }) {
  const nights = props.book.entities.filter(entity => entity.kind === 'night');
  if (!nights.length) return <div className="empty-note">尚无起居记录。</div>;
  return <>
    {nights.map(entity => {
      const record = entity.data as unknown as Night;
      return <details key={entity.id} className="right-drawer-row">
        <summary>
          <span className="right-drawer-row-name"><MarkdownText>{[`${record.date.year} 年 ${record.date.month} 月`, record.setting?.time_of_day, record.setting?.location].filter(Boolean).join(' · ')}</MarkdownText></span>
        </summary>
        <ScrollMessages turns={record.turns} />
        {record.result === 'unhandled' && <p className="right-drawer-row-sub">接不住</p>}
      </details>;
    })}
  </>;
}

export function RecordDrawer(props: {
  panel: Panel;
  alert: ReactNode;
  snapshot: Snapshot;
  book: Records;
  people: Entity[];
  hall: string[];
  audience: boolean;
  busy: boolean;
  setPanel: (panel: Panel) => void;
  onAction: (action: Action) => void;
}) {
  const title = panelTitle(props.panel);
  const { setPanel } = props;
  React.useEffect(() => {
    if (title === null) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') setPanel(null);
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [title, setPanel]);
  if (title === null) return null;
  return <>
    <button type="button" className="drawer-scrim" aria-label="收起" onClick={() => props.setPanel(null)} />
    <aside className="right-drawer open">
      <div className="right-drawer-brand">
        <div className="panel-title">{props.panel === 'roster' && <span aria-hidden="true">☆</span>}<span>{title}</span></div>
        <button type="button" className="icon-button" aria-label="收起" onClick={() => props.setPanel(null)}><CloseMark size={16} /></button>
      </div>
      <div className="right-drawer-body">
        {props.panel === 'roster' ? <RosterList people={props.people} hall={props.hall} audience={props.audience} busy={props.busy} alert={props.alert} onSummon={name => {
          props.onAction({ action: 'say', words: `宣${name}。` });
          setPanel(null);
        }} /> : <>
          {props.alert}
          <div className="right-drawer-list">
            {props.panel === 'settings' ? <SettingsForm initial={props.snapshot.settings} requiredSettings={props.snapshot.required_settings} onSave={settings => { void props.onAction({ action: 'settings', settings }); }} /> :
              props.panel === 'orders' ? <DecreeList book={props.book} /> :
                <HistoryList book={props.book} />}
          </div>
        </>}
      </div>
    </aside>
  </>;
}
