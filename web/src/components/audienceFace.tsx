import React, { type ReactNode, type RefObject, type KeyboardEvent } from 'react';
import type { Entity, Night, Turn } from '../types';
import { personLine } from './recordDrawer';
import { EmperorLine, lastSpeaker, Scene, sceneBlocks, Turns } from './scrollMessages';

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

function AudienceComposer(props: {
  input: string;
  composerDisabled: boolean;
  sendDisabled: boolean;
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
    <label className="chat-input" htmlFor="emperor-words"><span>朕谕</span>
      <textarea id="emperor-words" value={props.input} onChange={event => props.onInput(event.target.value)} disabled={props.composerDisabled} onKeyDown={onKeyDown} />
    </label>
    <div className="composer-actions">
      <button className="primary-action" disabled={props.sendDisabled}>发送</button>
      <button type="button" className="secondary-action composer-retreat" onClick={props.onDismiss}>散夜</button>
    </div>
  </form>;
}

export function AudienceFace(props: {
  year: number;
  month: number;
  setting: Night['setting'];
  hall: string[];
  people: Entity[];
  turns: Turn[];
  pending: string;
  live: string;
  notice: ReactNode;
  input: string;
  composerDisabled: boolean;
  sendDisabled: boolean;
  scrollRef: RefObject<HTMLDivElement | null>;
  onScroll: () => void;
  onInput: (value: string) => void;
  onSay: (words: string) => void;
  onDismiss: () => void;
  onMenu: () => void;
  onRoster: () => void;
  onOrders: () => void;
  onHistory: () => void;
  onSettings: () => void;
  drawer: ReactNode;
}) {
  const finished = React.useMemo(() => {
    const scenes = props.turns.map(turn => sceneBlocks(turn.scene));
    return { log: <Turns turns={props.turns} scenes={scenes} />, speaker: lastSpeaker(scenes.flat(), props.hall) };
  }, [props.turns, props.hall]);
  const liveBlocks = sceneBlocks(props.live);
  const speaker = lastSpeaker(liveBlocks, props.hall) || finished.speaker;
  const record = props.people.find(person => person.key === speaker);
  const caption = record ? personLine(record) : '';
  return <main className="game-shell audience-face">
    <section className="fullscreen-modal modal-bg-chat" role="dialog" aria-label="召对">
      <header className="modal-header">
        <div className="modal-title"><div><span>{props.year} 年 {props.month} 月</span></div></div>
        <div className="modal-header-actions">
          <button type="button" onClick={props.onMenu}>回主菜单</button>
          <button type="button" onClick={props.onRoster}>名册</button>
          <button type="button" onClick={props.onOrders}>案头</button>
          <button type="button" onClick={props.onHistory}>起居录</button>
          <button type="button" onClick={props.onSettings}>设置</button>
        </div>
      </header>
      <div className="chat-full-grid">
        <aside className="modal-pane minister-side">
          <HallHead setting={props.setting} year={props.year} month={props.month} />
          <HallRoster hall={props.hall} />
          <SpeakerColumn speaker={speaker} caption={caption} />
        </aside>
        <section className="modal-pane chat-main">
          <div className="chat-log" ref={props.scrollRef} onScroll={props.onScroll}>
            {finished.log}
            {props.pending && <EmperorLine text={props.pending} />}
            {props.live && <Scene blocks={liveBlocks} streaming />}
          </div>
          {props.notice}
          <AudienceComposer
            input={props.input} composerDisabled={props.composerDisabled} sendDisabled={props.sendDisabled}
            onInput={props.onInput} onSay={props.onSay} onDismiss={props.onDismiss} />
        </section>
      </div>
    </section>
    {props.drawer}
  </main>;
}
