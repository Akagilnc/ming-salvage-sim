import React from 'react';
import { createRoot } from 'react-dom/client';
import { fetchEventSource } from '@microsoft/fetch-event-source';
import { act, disconnected, records, request } from './api';
import { MenuPage, SettingsForm } from './components/menuPage';
import { MarkdownText } from './components/markdownText';
import { currentSpeaker, Scene, ScrollMessages } from './components/scrollMessages';
import type { Action, Panel, Records, Snapshot, TextUpdate } from './types';
import './styles.css';

export function App() {
  const [snapshot, setSnapshot] = React.useState<Snapshot | null>(null);
  const [book, setBook] = React.useState<Records>({ entities: [], facts: [] });
  const [error, setError] = React.useState('');
  const [streamError, setStreamError] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [live, setLive] = React.useState('');
  const [liveGazette, setLiveGazette] = React.useState('');
  const [reading, setReading] = React.useState<{ navigation: number; page: number | 'latest' } | null>(null);
  const previous = React.useRef<Snapshot | null>(null);
  const refreshing = React.useRef(0);
  // A later navigation supersedes action effects even when it selects the same save.
  const navigation = React.useRef(0);
  const choosingNow = React.useRef(new Set<string>());
  const [choosing, setChoosing] = React.useState<Set<string>>(new Set());
  const [pendingWords, setPendingWords] = React.useState('');
  const [input, setInput] = React.useState('');
  const [panel, selectPanel] = React.useState<Panel>(null);
  function setPanel(next: Panel) {
    setError(''); selectPanel(next);
  }
  const scroll = React.useRef<HTMLDivElement>(null);
  const follow = React.useRef(true);

  const refresh = React.useEffectEvent(async (value: Snapshot) => {
    const request = ++refreshing.current;
    try {
      const before = previous.current;
      if (before?.navigation === value.navigation && before?.game && value.game
        && (before.game.date.year !== value.game.date.year || before.game.date.month !== value.game.date.month)) {
        setReading({ navigation: value.navigation, page: 'latest' });
        if (panel) setPanel(null);
      }
      setLive(value.game?.live.delta ?? ''); setLiveGazette(value.game?.live.gazette ?? '');
      if (before?.navigation !== value.navigation) {
        setBook({ entities: [], facts: [] });
        setPendingWords(''); setBusy(false);
        selectPanel(null); setReading(current => current?.navigation === value.navigation ? current : null); setInput(''); setError('');
        choosingNow.current.clear(); setChoosing(new Set());
      }
      previous.current = value;
      setStreamError('');
      // Apply stream state in arrival order; a later hall event must not be
      // overwritten when this state's slower records request finishes.
      setSnapshot(value);
      if (!value.game?.running) { setLive(''); setPendingWords(''); setLiveGazette(''); }
      const contents = value.save ? await records() : { entities: [], facts: [] };
      if (request !== refreshing.current) return;
      setBook(contents);
    } catch (reason) {
      // Only the current refresh owns either results or errors on this page.
      if (request === refreshing.current) setError((reason as Error).message);
    }
  });

  React.useEffect(() => {
    const controller = new AbortController();
    void fetchEventSource('/stream', {
      signal: controller.signal, openWhenHidden: true,
      async fetch(input, init) {
        const response = await request(input, init);
        if (!response.body) return response;
        // Translate a broken response body before the SSE parser sees it.
        const stream = new TransformStream<Uint8Array, Uint8Array>();
        void response.body.pipeTo(stream.writable, { preventAbort: true }).catch(cause =>
          stream.writable.abort(new Error(disconnected, { cause })));
        return new Response(stream.readable, response);
      },
      onmessage({ event, data }) {
        if (event === 'state') void refresh(JSON.parse(data) as Snapshot);
        else if (event === 'delta') {
          const { text } = JSON.parse(data) as { text: TextUpdate };
          setLive(previous => typeof text === 'string' ? previous + text : text.replace);
        } else if (event === 'gazette') {
          const chunk = JSON.parse(data) as TextUpdate;
          setLiveGazette(text => typeof chunk === 'string' ? text + chunk : chunk.replace);
        } else if (event === 'hall') {
          const hall = JSON.parse(data) as string[];
          setSnapshot(value => value?.game?.night ? {
            ...value, game: { ...value.game, night: { ...value.game.night, hall } },
          } : value);
        }
      },
      onclose() { throw new Error(disconnected); }, // Reconnect on EOF, as EventSource did.
      onerror(reason: Error) { setStreamError(reason.message); },
    });
    return () => controller.abort();
  }, []);

  React.useLayoutEffect(() => {
    if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [live, snapshot?.game?.night?.turns.length]);

  async function action(value: Action) {
    const navigating = ['new', 'continue', 'load', 'menu'].includes(value.action);
    const owner = navigating ? ++navigation.current : navigation.current;
    let shared = previous.current?.navigation ?? 0;
    setError('');
    if (value.action === 'choose' && value.petition) {
      if (choosingNow.current.has(value.petition)) return;
      choosingNow.current.add(value.petition);
      setChoosing(new Set(choosingNow.current));
    }
    else if (value.action !== 'dismiss' && value.action !== 'menu') setBusy(true);
    if (value.action === 'say') { setPendingWords(value.words ?? ''); setLive(''); follow.current = true; }
    try {
      const result = await act(value);
      if (navigating) shared = result.navigation ?? shared;
      if (owner !== navigation.current || (previous.current?.navigation ?? 0) > shared) return;
      if (value.action === 'open') follow.current = true;
      if (value.action === 'settings') setPanel(null);
      if (value.action === 'new' || value.action === 'continue' || value.action === 'load') { setPanel(null); setReading(value.action === 'new' ? { navigation: shared, page: 'latest' } : null); }
    } catch (reason) { if (owner === navigation.current && previous.current?.navigation === shared) setError((reason as Error).message); }
    finally {
      if (owner !== navigation.current || previous.current?.navigation !== shared) return;
      if (value.action === 'choose') {
        choosingNow.current.delete(value.petition!);
        setChoosing(new Set(choosingNow.current));
      }
      else if (value.action !== 'dismiss') setBusy(false);
    }
  }

  if (!snapshot) return <main className="loading">{streamError || '正在打开…'}</main>;
  const streamAlert = streamError && <div role="alert">{streamError}</div>;
  const alert = (streamError || error) && <div className="request-error">
    {streamAlert}{error && <div role="alert">{error}</div>}
  </div>;
  if (!snapshot.game) return <MenuPage snapshot={snapshot} onAction={action} busy={busy} alert={alert} panel={panel} setPanel={setPanel} />;

  const game = snapshot.game;
  const night = game.night;
  const audience = game.face === 'audience';
  const deskActionDisabled = busy || game.running || game.face === 'month';
  const turns = night?.turns ?? [];
  const speaker = currentSpeaker(turns, live, night?.hall ?? []);
  const people = book.entities.filter(entity => entity.kind === 'person');
  const gazetteRecords = [
    ...book.entities.filter(entity => entity.kind === 'gazette').map(entity => entity.data),
    ...book.facts.filter(fact => fact.kind === 'gazette').map(fact => fact.detail),
  ];
  const gazettes = gazetteRecords.map(record => String(record.text ?? ''));
  const monthGazetteRecord = gazetteRecords.find(record => {
    const date = record.date as typeof game.date | undefined;
    return date?.year === game.date.year && date.month === game.date.month;
  });
  const monthGazette = String(monthGazetteRecord?.text ?? liveGazette);
  const readingPage = reading?.navigation === snapshot.navigation ? reading.page : null;
  const gazette = readingPage === 'latest' ? (liveGazette || gazettes.at(-1))
    : readingPage === null ? null : gazettes[readingPage];
  const pending = game.pending?.payload.words || pendingWords || game.failure?.payload.words;
  const failure = game.failure && <div className="system-failure" role="alert">
    此处未能完成。{game.failure.payload.message} {game.failure.payload.log && <>错误记录：<code>{game.failure.payload.log}</code>，请把它发给作者。</>}
    <button disabled={busy || game.running} onClick={() => void action({ action: 'retry' })}>重试</button>
  </div>;

  if (game.face !== 'month' && readingPage !== null && gazette != null) return <main className="game desk">
    <header className="topbar"><h1>残明朱批</h1><span>{game.date.year} 年 {game.date.month} 月</span></header>
    {streamAlert && <div className="request-error">{streamAlert}</div>}
    <div className="court-layout"><section className="paper"><div className="scroll">
      <article className="gazette"><h2>邸报</h2><MarkdownText streaming={readingPage === 'latest' && Boolean(liveGazette)}>{gazette}</MarkdownText>
        <button onClick={() => setReading(null)}>朕已知悉</button>
      </article>
    </div></section></div>
  </main>;

  return <main className={`game ${audience ? 'audience' : 'desk'}`}>
    <header className="topbar">
      <h1>残明朱批</h1><span>{game.date.year} 年 {game.date.month} 月</span>
      <nav><button onClick={() => setPanel(panel === 'roster' ? null : 'roster')}>名册</button>
        <button onClick={() => setPanel(panel === 'orders' ? null : 'orders')}>案头</button>
        <button onClick={() => setPanel(panel === 'history' ? null : 'history')}>起居录</button>
        <button onClick={() => setPanel(panel === 'settings' ? null : 'settings')}>设置</button>
        <button onClick={() => void action({ action: 'menu' })}>回主菜单</button>
      </nav>
      {audience ? <button onClick={() => void action({ action: 'dismiss' })}>退朝</button>
        : <button disabled={deskActionDisabled} onClick={() => void action({ action: 'open' })}>召对</button>}
    </header>
    {!panel && alert}
    <div className="court-layout">
      {audience && <aside className="portrait">
        {speaker && <><img src={`/portraits/minister_${encodeURIComponent(speaker)}.png`} alt={speaker} /><h2>{speaker}</h2></>}
        <img className="attendant-avatar" src="/portraits/minister_王承恩.png" alt="王承恩" />
      </aside>}
      <section className="paper">
        {game.face === 'desk' && game.unhandled_monthly.map(item => <div key={item.entity_id} className="unhandled" role="status">
          本月接不住
        </div>)}
        <div className="scroll" ref={scroll} onScroll={() => {
          const element = scroll.current;
          if (element) follow.current = element.scrollHeight - element.scrollTop - element.clientHeight < 70;
        }}>
          {audience ? <>
            <ScrollMessages turns={turns} />
            {pending && <div className="emperor"><small>朕</small><MarkdownText>{pending}</MarkdownText></div>}
            {live && <Scene text={live} streaming />}
            {failure}
          </> : <>
            <h2>{game.face === 'month' && !game.petitions.some(p => p.blocking) ? '核账期' : '案头'}</h2>
            {failure}
            {game.face === 'month' && game.running && !game.petitions.length && !monthGazette && !failure && <p role="status">正在过月，请稍候。</p>}
          {game.face === 'month' && monthGazette && <article className="gazette">
            <h2>邸报</h2><MarkdownText streaming={!monthGazetteRecord && Boolean(liveGazette)}>{monthGazette}</MarkdownText>
          </article>}
          {night?.result === 'unhandled' && <p className="unhandled">接不住</p>}
          {game.petitions.map(petition => <article className="petition" key={petition.id}>
            <header>奏疏{petition.signer && <MarkdownText>{petition.signer}</MarkdownText>}</header>
            {petition.target && <MarkdownText>{`被劾人：${petition.target}`}</MarkdownText>}
            {petition.revision_of && <small>改票</small>}
            <MarkdownText>{petition.text}</MarkdownText>
            {petition.options.map((option, index) => <button disabled={choosing.has(petition.id)} key={index} onClick={() => void action({ action: 'choose', petition: petition.id, option: index })}><MarkdownText>{option}</MarkdownText></button>)}
          </article>)}
          {game.returned_petitions.map(({ petition, awaiting_drafter }) => <article className="petition" key={petition.id}>
            <header>待改票<MarkdownText>{petition.signer ?? ''}</MarkdownText></header><MarkdownText>{petition.text}</MarkdownText>
            <small>{awaiting_drafter ? '无人改票，待补任后再呈' : '已发回，待改票再呈'}</small>
          </article>)}
          </>}
        </div>
        {audience ? <form className="composer" onSubmit={event => {
          event.preventDefault(); if (!input.trim()) return;
          const words = input; setInput(''); void action({ action: 'say', words });
        }}>
          <label htmlFor="emperor-words">朕谕</label><textarea id="emperor-words" value={input} onChange={event => setInput(event.target.value)} disabled={busy || game.running} onKeyDown={event => {
            if (event.key === 'Enter' && event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
              event.preventDefault(); event.currentTarget.form?.requestSubmit();
            }
          }} />
          <button disabled={busy || game.running || !input.trim()}>发送</button>
        </form> : <footer className="desk-actions"><button disabled={deskActionDisabled} onClick={() => void action({ action: 'month' })}>过月</button></footer>}
      </section>
      {panel && <aside className="drawer">
        <button className="close" onClick={() => setPanel(null)}>合上</button>
        {alert}
        {panel === 'settings' ? <SettingsForm initial={snapshot.settings} requiredSettings={snapshot.required_settings} onSave={settings => { void action({ action: 'settings', settings }); }} /> :
          panel === 'roster' ? <><h2>名册</h2>{people.map(person => <article key={person.id}>
            <header><MarkdownText>{person.key}</MarkdownText></header><MarkdownText>{[
              ((person.data.appointments ?? []) as { office: string; territory: string; role: string }[]).map(a => `${a.role === 'acting' ? '署' : ''}${a.territory}${a.office}`).join('、') || String(person.data.identity_description ?? ''),
              String(person.data.location ?? ''), String(person.data.status ?? ''),
            ].filter(Boolean).join(' · ')}</MarkdownText>
            {audience && <button disabled={busy || game.running} onClick={() => void action({ action: 'say', words: `宣${person.key}。` })}>宣召</button>}
          </article>)}</> : panel === 'orders' ? <><h2>旨意去向</h2>{book.entities.filter(entity => entity.kind === 'decree').map(entity => <article key={entity.id}>
            <MarkdownText>{String(entity.data.text)}</MarkdownText><MarkdownText>{`${String(entity.data.origin)} · ${String(entity.data.people)}`}</MarkdownText>
            {book.facts.filter(fact => fact.entity_id === entity.id && fact.kind === 'secret_report').map((fact, index) => <details className="gazette" key={index}>
              <summary>密报 · {String((fact.detail.date as { year: number; month: number }).year)} 年 {String((fact.detail.date as { year: number; month: number }).month)} 月</summary>
              <MarkdownText>{String(fact.detail.text)}</MarkdownText>
            </details>)}
          </article>)}</> : <><h2>起居录</h2>{book.entities.filter(entity => entity.kind === 'night').map(entity => {
            const record = entity.data as unknown as NonNullable<typeof night>;
            return <details key={entity.id}>
              <summary><MarkdownText>{[`${record.date.year} 年 ${record.date.month} 月`, record.setting?.time_of_day, record.setting?.location].filter(Boolean).join(' · ')}</MarkdownText></summary>
              <ScrollMessages turns={record.turns} />
              {record.result === 'unhandled' && <p className="unhandled">接不住</p>}
            </details>;
          })}<h2>历期邸报</h2>{gazettes.map((_text, index) => <button key={index} onClick={() => { setReading({ navigation: snapshot.navigation, page: index }); setPanel(null); }}>第 {index + 1} 期</button>)}</>}
      </aside>}
    </div>
  </main>;
}

createRoot(document.getElementById('root')!).render(<App />);
