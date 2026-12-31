import React, { type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import type { AskTopic, Entity, Night } from '../types';
import { personLine } from './recordDrawer';
import { lastSpeaker, Scene, sceneBlocks } from './scrollMessages';
import { VanishingImage } from './vanishingImage';

export function HallHead(props: { setting: Night['setting']; year: number; month: number }) {
  return <div className="minister-profile"><div>
    {props.setting && <h2>{props.setting.location} · {props.setting.time_of_day}</h2>}
    <p>{props.year} 年 {props.month} 月 · 在场诸人</p>
  </div></div>;
}

function HallRoster(props: { hall: string[]; speaker: string; onSelect: (name: string) => void }) {
  return <div className="p-roster p-compact" aria-label="在殿花名册">
    {props.hall.map(name => <button type="button" key={name}
      className={name === props.speaker ? 'p-roster-item is-speaking' : 'p-roster-item'}
      aria-pressed={name === props.speaker} onClick={() => props.onSelect(name)}>
      <VanishingImage name={name} framed />
      <span>{name}</span>
    </button>)}
  </div>;
}

function SpeakerColumn(props: { speaker: string; caption: string }) {
  const [failed, setFailed] = React.useState(false);
  return <div className="audience-portrait-block">
    <div className={failed || !props.speaker ? 'chat-portrait-wrap no-portrait' : 'chat-portrait-wrap'}>
      {props.speaker && <>
        <VanishingImage key={props.speaker} name={props.speaker} framed={false} onFailure={setFailed} />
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

function formatDecreeWords(raw: string): string {
  const trimmed = raw.trim();
  return /^(?:传朕旨意|朕降旨|着即|降旨|传旨|旨意)/.test(trimmed) ? trimmed : `传朕旨意：${trimmed}`;
}

// The buttons wrap as more people arrive. Leave the whole row below both drawer layers.
function reserveActions(actions: HTMLDivElement | null) {
  if (!actions) return;
  const root = actions.closest<HTMLElement>('.audience-face')!;
  const update = () => {
    const bottom = window.innerHeight - actions.getBoundingClientRect().top;
    root.style.setProperty('--actions-space', `${bottom}px`);
  };
  update();
  const observer = new ResizeObserver(update);
  observer.observe(actions);
  observer.observe(root);
  return () => observer.disconnect();
}

export function AudienceComposer(props: {
  askTopic: AskTopic | null;
  onClearAskTopic: () => void;
  input: string;
  composerDisabled: boolean;
  sendDisabled: boolean;
  dismissDisabled: boolean;
  waitingPeople: string[];
  onInput: (value: string) => void;
  onSay: (words: string) => void;
  onRoster: () => void;
  onDismiss: () => void;
}) {
  const textarea = React.useRef<HTMLTextAreaElement>(null);
  React.useEffect(() => {
    if (props.askTopic && !props.composerDisabled) textarea.current?.focus();
  }, [props.askTopic, props.composerDisabled]);
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const words = props.input.trim();
    if (!words) return;
    props.onInput('');
    props.onSay(words);
  };
  const issueDecree = () => {
    if (!props.input.trim()) return;
    props.onInput('');
    props.onSay(formatDecreeWords(props.input));
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  };
  return <form className="chat-composer" onSubmit={submit}>
    <div className="chat-input">
      {props.askTopic && <div className="ask-chip">
        <span>所指文书：{props.askTopic.label}</span>
        <button type="button" aria-label="移除所指文书" onClick={props.onClearAskTopic}>×</button>
      </div>}
      <textarea ref={textarea} aria-label="朕谕" placeholder={props.askTopic
        ? '就此文书向王承恩发问…（Enter 发送，Shift+Enter 换行）'
        : '输入问话或旨意…（Enter 发送问话，Shift+Enter 换行）'} value={props.input} onChange={event => props.onInput(event.target.value)} disabled={props.composerDisabled} onKeyDown={onKeyDown} />
    </div>
    <div ref={reserveActions} className="composer-actions">
      <button type="submit" className="secondary-action" disabled={props.sendDisabled}
        title="按原话送呈殿上，适合问计商议（若承接拟稿表示认可仍可能成旨）">问话</button>
      <button type="button" className="primary-action" disabled={props.sendDisabled}
        onClick={issueDecree} title="明言降旨拍板，退朝后交有司落实">明发圣旨</button>
      <button type="button" className="secondary-action" disabled={props.composerDisabled}
        onClick={props.onRoster} title="打开名册，点选臣工宣召入殿">宣召臣工</button>
      {props.waitingPeople.map(name => <button key={name} type="button" className="secondary-action"
        disabled={props.composerDisabled} onClick={() => props.onSay(`宣${name}入殿`)}>宣{name}入殿</button>)}
      <button type="button" className="secondary-action composer-retreat" onClick={props.onDismiss}
        disabled={props.dismissDisabled} title={props.dismissDisabled ? "大臣回话中，请稍候" : "结束本场召对，返回案头"}>退朝回殿</button>
    </div>
  </form>;
}

export function AudienceClosed(props: { onLeave: () => void }) {
  return <div className="chat-composer">
    <div ref={reserveActions} className="composer-actions">
      <button type="button" className="primary-action" onClick={props.onLeave}>回案头</button>
    </div>
  </div>;
}

export function AudienceFace(props: {
  header: ReactNode;
  hallHead: ReactNode;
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
  const liveSpeaker = lastSpeaker(liveBlocks, props.names);
  const activeSpeaker = liveSpeaker || props.finishedSpeaker || props.names[0] || '';
  const [selectedSpeaker, setSelectedSpeaker] = React.useState<string | null>(null);
  React.useLayoutEffect(() => setSelectedSpeaker(null), [activeSpeaker, liveSpeaker]);
  const speaker = selectedSpeaker && props.names.includes(selectedSpeaker) ? selectedSpeaker : activeSpeaker;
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
          {props.hallHead}
          <HallRoster hall={props.names} speaker={speaker} onSelect={setSelectedSpeaker} />
          <SpeakerColumn key={speaker} speaker={speaker} caption={caption} />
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
