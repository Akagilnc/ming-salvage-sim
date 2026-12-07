import type { ReactNode } from 'react';
import type { Action, Entity, Night, Panel, Records, Snapshot } from '../types';
import { SettingsForm } from './menuPage';
import { MarkdownText } from './markdownText';
import { ScrollMessages } from './scrollMessages';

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
  const panel = props.panel;
  if (panel !== 'roster' && panel !== 'orders' && panel !== 'history' && panel !== 'settings') return null;
  return <aside className="drawer">
    <button className="close" onClick={() => props.setPanel(null)}>合上</button>
    {props.alert}
    {panel === 'settings' ? <SettingsForm initial={props.snapshot.settings} requiredSettings={props.snapshot.required_settings} onSave={settings => { void props.onAction({ action: 'settings', settings }); }} /> :
      panel === 'roster' ? <><h2>名册</h2>{props.people.map(person => <article key={person.id}>
        <header><MarkdownText>{person.key}</MarkdownText></header><MarkdownText>{[
          ((person.data.appointments ?? []) as { office: string; territory: string; role: string }[]).map(a => `${a.role === 'acting' ? '署' : ''}${a.territory}${a.office}`).join('、') || String(person.data.identity_description ?? ''),
          String(person.data.location ?? ''), String(person.data.status ?? ''),
        ].filter(Boolean).join(' · ')}</MarkdownText>
        {props.audience && <button disabled={props.busy || props.running} onClick={() => void props.onAction({ action: 'say', words: `宣${person.key}。` })}>宣召</button>}
      </article>)}</> : panel === 'orders' ? <><h2>旨意去向</h2>{props.book.entities.filter(entity => entity.kind === 'decree').map(entity => <article key={entity.id}>
        <MarkdownText>{String(entity.data.text)}</MarkdownText><MarkdownText>{`${String(entity.data.origin)} · ${String(entity.data.people)}`}</MarkdownText>
        {props.book.facts.filter(fact => fact.entity_id === entity.id && fact.kind === 'secret_report').map((fact, index) => <details className="gazette" key={index}>
          <summary>密报 · {String((fact.detail.date as { year: number; month: number }).year)} 年 {String((fact.detail.date as { year: number; month: number }).month)} 月</summary>
          <MarkdownText>{String(fact.detail.text)}</MarkdownText>
        </details>)}
      </article>)}</> : <><h2>起居录</h2>{props.book.entities.filter(entity => entity.kind === 'night').map(entity => {
        const record = entity.data as unknown as Night;
        return <details key={entity.id}>
          <summary><MarkdownText>{[`${record.date.year} 年 ${record.date.month} 月`, record.setting?.time_of_day, record.setting?.location].filter(Boolean).join(' · ')}</MarkdownText></summary>
          <ScrollMessages turns={record.turns} />
          {record.result === 'unhandled' && <p className="unhandled">接不住</p>}
        </details>;
      })}<h2>历期邸报</h2>{props.gazettes.map((_text, index) => <button key={index} onClick={() => { props.setReading({ navigation: props.navigation, page: index }); props.setPanel(null); }}>第 {index + 1} 期</button>)}</>}
  </aside>;
}
