import React, { type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import type { Entity, Night } from '../types';
import { personLine } from './recordDrawer';
import { lastSpeaker, Scene, sceneBlocks } from './scrollMessages';

function portraitSrc(name: string): string {
  return `/portraits/minister_${encodeURIComponent(name)}.png`;
}

function VanishingImage(props: { name: string; framed: boolean }) {
  const [hidden, setHidden] = React.useState(false);
  if (hidden) return null;
  const image = <img src={portraitSrc(props.name)} alt={props.name} onError={() => setHidden(true)} />;
  return props.framed ? <div className="p-avatar">{image}</div> : image;
}

function HallHead(props: { setting: Night['setting']; year: number; month: number }) {
  return <div className="minister-profile"><div>
    {props.setting && <h2>{props.setting.location} · {props.setting.time_of_day}</h2>}
    <p>{props.year} 年 {props.month} 月 · 在场诸人</p>
  </div></div>;
}

function HallRoster(props: { hall: string[] }) {
  return <div className="p-roster p-compact" aria-label="在殿花名册">
    {props.hall.map(name => <div className="p-roster-item" key={name}>
      <VanishingImage name={name} framed />
      <div>{name}</div>
    </div>)}
  </div>;
}

export function HallPane(props: { setting: Night['setting']; year: number; month: number; hall: string[] }) {
  return <>
    <HallHead setting={props.setting} year={props.year} month={props.month} />
    <HallRoster hall={props.hall} />
  </>;
}

function SpeakerColumn(props: { speaker: string; caption: string }) {
  return <div className="audience-portrait-block">
    <VanishingImage name="王承恩" framed />
    <div className="chat-portrait-wrap">
      {props.speaker && <>
        <VanishingImage key={props.speaker} name={props.speaker} framed={false} />
        <div className="p-portrait-cap"><b>{props.speaker}</b>{props.caption}</div>
      </>}
    </div>
  </div>;
}

export function AudienceHeader(props: {
  year: number;
  month: number;
  onMenu: () => void;
  onRoster: () => void;
  onOrders: () => void;
  onHistory: () => void;
  onSettings: () => void;
}) {
  return <header className="modal-header">
    <div className="modal-title"><div><span>{props.year} 年 {props.month} 月</span></div></div>
    <div className="modal-header-actions">
      <button type="button" onClick={props.onRoster}>名册</button>
      <button type="button" onClick={props.onOrders}>案头</button>
      <button type="button" onClick={props.onHistory}>起居录</button>
      <button type="button" onClick={props.onSettings}>设置</button>
      <button type="button" className="header-menu-btn" onClick={props.onMenu}>回主菜单</button>
    </div>
  </header>;
}

export function AudienceComposer(props: {
  input: string;
  composerDisabled: boolean;
  sendDisabled: boolean;
  dismissDisabled: boolean;
  waitingPeople: string[];
  onInput: (value: string) => void;
  onSay: (words: string) => void;
  onDismiss: () => void;
}) {
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!props.input.trim()) return;
    const words = props.input;
    props.onInput('');
    props.onSay(words);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  };
  return <form className="chat-composer" onSubmit={submit}>
    <div className="chat-input">
      <textarea aria-label="朕谕" placeholder="陛下有何旨意…（问计不成旨，拍板须明言降旨；宣 X / 退朝 都是话）" value={props.input} onChange={event => props.onInput(event.target.value)} disabled={props.composerDisabled} onKeyDown={onKeyDown} />
    </div>
    <div className="composer-actions">
      <button className="primary-action" disabled={props.sendDisabled}>奏</button>
      {props.waitingPeople.map(name => <button key={name} type="button" className="secondary-action"
        disabled={props.composerDisabled} onClick={() => props.onSay(`宣${name}入殿`)}>宣{name}入殿</button>)}
      <button type="button" className="secondary-action composer-retreat" onClick={props.onDismiss}
        disabled={props.dismissDisabled} title={props.dismissDisabled ? "大臣回话中，请稍候" : undefined}>散夜</button>
    </div>
  </form>;
}

export function AudienceClosed(props: { onLeave: () => void }) {
  return <div className="chat-composer">
    <div className="composer-actions">
      <button type="button" className="primary-action" onClick={props.onLeave}>回案头</button>
    </div>
  </div>;
}

export function AudienceFace(props: {
  header: ReactNode;
  hall: ReactNode;
  said: ReactNode;
  foot: ReactNode;
  drawer: ReactNode;
  live: string;
  waitingReply?: boolean;
  names: string[];
  people: Entity[];
  finishedSpeaker: string;
  follow: RefObject<boolean>;
}) {
  const scroll = React.useRef<HTMLDivElement>(null);
  const liveBlocks = sceneBlocks(props.live, true);
  const speaker = lastSpeaker(liveBlocks, props.names) || props.finishedSpeaker;
  const record = props.people.find(person => person.key === speaker);
  const caption = record ? personLine(record) : '';
  // Every commit can move the log's end: a new turn or stream chunk, the emperor's pending line, or a failure row in the foot that shortens the log.
  React.useLayoutEffect(() => {
    if (props.follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  });
  return <main className="game-shell audience-face">
    <section className="fullscreen-modal modal-bg-chat" role="dialog" aria-label="召对">
      {props.header}
      <div className="chat-full-grid">
        <aside className="modal-pane minister-side">
          {props.hall}
          <SpeakerColumn speaker={speaker} caption={caption} />
        </aside>
        <section className="modal-pane chat-main">
          <div className="chat-log" ref={scroll} onScroll={() => {
            const element = scroll.current;
            if (element) props.follow.current = element.scrollHeight - element.scrollTop - element.clientHeight < 70;
          }}>
            {props.said}
            {props.live && <Scene blocks={liveBlocks} streaming />}
            {props.waitingReply && <p className="chat-system-note" role="status">臣工正在拟对中…</p>}
          </div>
          {props.foot}
        </section>
      </div>
    </section>
    {props.drawer}
  </main>;
}
