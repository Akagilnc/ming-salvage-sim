import type { ReactNode } from 'react';
import type { Action, Entity, Night, Panel, Records, Snapshot } from '../types';
import { SettingsForm } from './menuPage';
import { MarkdownText } from './markdownText';
import { ScrollMessages } from './scrollMessages';

function panelTitle(panel: Panel): string | null {
  if (panel === 'roster') return '名册';
  if (panel === 'orders') return '旨意去向';
  if (panel === 'history') return '起居录';
  if (panel === 'settings') return '设置';
  return null;
}

export function personLine(person: Entity): string {
  const appointments = (person.data.appointments ?? []) as { office: string; territory: string; role: string }[];
  return [
    appointments.map(item => `${item.role === 'acting' ? '署' : ''}${item.territory}${item.office}`).join('、') || String(person.data.identity_description ?? ''),
    String(person.data.location ?? ''),
    String(person.data.status ?? ''),
  ].filter(Boolean).join(' · ');
}

function RosterList(props: {
  people: Entity[];
  audience: boolean;
  busy: boolean;
  running: boolean;
  onAction: (action: Action) => void;
}) {
  return <>{props.people.map(person => <div key={person.id} className="right-drawer-row right-drawer-row-minister">
    <div className="right-drawer-minister-row">
      <div className="right-drawer-row-name"><MarkdownText>{person.key}</MarkdownText></div>
      <div className="right-drawer-minister-office"><MarkdownText>{personLine(person)}</MarkdownText></div>
    </div>
    {props.audience && <button type="button" disabled={props.busy || props.running} onClick={() => void props.onAction({ action: 'say', words: `宣${person.key}。` })}>宣召</button>}
  </div>)}</>;
}

function DecreeList(props: { book: Records }) {
  return <>{props.book.entities.filter(entity => entity.kind === 'decree').map(entity => <div key={entity.id} className="right-drawer-row right-drawer-row-building">
    <div className="right-drawer-row-name"><MarkdownText>{String(entity.data.text)}</MarkdownText></div>
    <div className="right-drawer-row-meta"><MarkdownText>{`${String(entity.data.origin)} · ${String(entity.data.people)}`}</MarkdownText></div>
    {props.book.facts.filter(fact => fact.entity_id === entity.id && fact.kind === 'secret_report').map((fact, index) => <details className="gazette" key={index}>
      <summary>密报 · {String((fact.detail.date as { year: number; month: number }).year)} 年 {String((fact.detail.date as { year: number; month: number }).month)} 月</summary>
      <MarkdownText>{String(fact.detail.text)}</MarkdownText>
    </details>)}
  </div>)}</>;
}

function HistoryList(props: {
  book: Records;
  gazettes: string[];
  navigation: number;
  setReading: (reading: { navigation: number; page: number | 'latest' } | null) => void;
  setPanel: (panel: Panel) => void;
}) {
  return <>
    {props.book.entities.filter(entity => entity.kind === 'night').map(entity => {
      const record = entity.data as unknown as Night;
      return <details key={entity.id} className="right-drawer-row">
        <summary>
          <span className="right-drawer-row-name"><MarkdownText>{[`${record.date.year} 年 ${record.date.month} 月`, record.setting?.time_of_day, record.setting?.location].filter(Boolean).join(' · ')}</MarkdownText></span>
        </summary>
        <ScrollMessages turns={record.turns} />
        {record.result === 'unhandled' && <p className="right-drawer-row-sub">接不住</p>}
      </details>;
    })}
    <div className="right-drawer-section-title">历期邸报</div>
    {props.gazettes.map((_text, index) => <button type="button" key={index} className="right-drawer-row" onClick={() => { props.setReading({ navigation: props.navigation, page: index }); props.setPanel(null); }}>
      <span className="right-drawer-row-name">第 {index + 1} 期</span>
    </button>)}
  </>;
}

export function RecordDrawer(props: {
  panel: Panel;
  alert: ReactNode;
  snapshot: Snapshot;
  book: Records;
  people: Entity[];
  audience: boolean;
  busy: boolean;
  running: boolean;
  navigation: number;
  gazettes: string[];
  setPanel: (panel: Panel) => void;
  setReading: (reading: { navigation: number; page: number | 'latest' } | null) => void;
  onAction: (action: Action) => void;
}) {
  const title = panelTitle(props.panel);
  if (title === null) return null;
  return <>
    <button type="button" className="drawer-scrim" aria-label="收起" onClick={() => props.setPanel(null)} />
    <aside className="right-drawer open">
      <div className="right-drawer-brand">
        <div className="panel-title"><span>{title}</span></div>
        <button type="button" className="icon-button" aria-label="收起" onClick={() => props.setPanel(null)}>✕</button>
      </div>
      <div className="right-drawer-body">
        {props.alert}
        <div className="right-drawer-list">
          {props.panel === 'settings' ? <SettingsForm initial={props.snapshot.settings} requiredSettings={props.snapshot.required_settings} onSave={settings => { void props.onAction({ action: 'settings', settings }); }} /> :
            props.panel === 'roster' ? <RosterList people={props.people} audience={props.audience} busy={props.busy} running={props.running} onAction={props.onAction} /> :
              props.panel === 'orders' ? <DecreeList book={props.book} /> :
                <HistoryList book={props.book} gazettes={props.gazettes} navigation={props.navigation} setReading={props.setReading} setPanel={props.setPanel} />}
        </div>
      </div>
    </aside>
  </>;
}
