import React from 'react';
import { createRoot } from 'react-dom/client';
import { fetchEventSource } from '@microsoft/fetch-event-source';
import { act, disconnected, records, request } from './api';
import { AudienceFace } from './components/audienceFace';
import { DeskStudy } from './components/deskStudy';
import { FailureRow, RequestNote } from './components/failureRow';
import { gazetteMasthead, gazetteRecordMasthead } from './components/gazetteDocument';
import { MenuPage } from './components/menuPage';
import { RecordDrawer } from './components/recordDrawer';
import { ReportModal } from './components/reportModal';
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
      fetch: request, signal: controller.signal, openWhenHidden: true,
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

  if (!snapshot) return <div className="loading-screen"><div className="loading-panel"><p>{streamError || '正在打开…'}</p></div></div>;
  const streamAlert = streamError && <div role="alert">{streamError}</div>;
  const alert = (streamError || error) && <div className="request-error">
    {streamAlert}{error && <div role="alert">{error}</div>}
  </div>;
  if (!snapshot.game) return <MenuPage snapshot={snapshot} onAction={action} busy={busy} alert={alert} panel={panel} setPanel={setPanel} />;

  const game = snapshot.game;
  const night = game.night;
  const audience = game.face === 'audience';
  const month = game.face === 'month';
  const deskActionDisabled = busy || game.running || month;
  const turns = night?.turns ?? [];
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
  const drawerOpen = panel === 'roster' || panel === 'orders' || panel === 'history' || panel === 'settings';
  const pastGazette = !month && typeof readingPage === 'number' && gazette != null
    ? { text: gazette, record: gazetteRecords[readingPage] }
    : null;
  // Layer order: menu popover (inside the face), past gazette, drawer, face.
  const top = panel === 'menu' ? 'face' : pastGazette ? 'gazette' : drawerOpen ? 'drawer' : 'face';
  // The chat form is the audience face with no past gazette open. Every other landing, including that report modal, uses the desk row.
  const form = audience && top !== 'gazette' ? 'chat-system-note danger chat-failure-note' : 'p-sysline';
  const rows = <>
    {game.failure && <FailureRow item={game.failure} retryable disabled={busy || game.running} onRetry={() => void action({ action: 'retry' })} form={form} />}
    {!audience && !month && game.reported && <FailureRow item={game.reported} retryable={false} disabled={false} onRetry={() => void action({ action: 'retry' })} form={form} />}
    <RequestNote streamError={streamError} error={error} form={form} />
  </>;
  // The slot is the notice on every landing. Between the audience log and the composer the rows stay bare.
  const notice = <div className="notice-slot">{rows}</div>;
  const pending = game.pending?.payload.words || pendingWords || game.failure?.payload.words;

  if (!month && readingPage === 'latest' && gazette != null) return <DeskStudy
    plaqueOnly year={game.date.year} month={game.date.month} notice={notice} menuOpen={panel === 'menu'}
    onToggleMenu={() => setPanel(panel === 'menu' ? null : 'menu')}
    onMainMenu={() => void action({ action: 'menu' })}
    onClose={() => setPanel(null)}
    gazette={{
      text: gazette, streaming: Boolean(liveGazette),
      // The month has already advanced here; the masthead carries the issue's own date.
      masthead: gazetteRecordMasthead(gazetteRecords.find(record => record.text === gazette)), dismissDisabled: false,
      onDismiss: () => setReading(null),
    }} />;

  // The month face does not open past issues.
  const historicalGazette = pastGazette
    ? <ReportModal text={pastGazette.text} record={pastGazette.record} onClose={() => setReading(null)} alert={top === 'gazette' ? notice : null} />
    : null;
  const recordDrawer = <RecordDrawer
    panel={panel} alert={top === 'drawer' ? notice : null} snapshot={snapshot} book={book} people={people}
    audience={audience} busy={busy} running={game.running} navigation={snapshot.navigation}
    gazettes={gazettes} setPanel={setPanel} setReading={setReading} onAction={action}
  />;
  if (audience) return <>
    <AudienceFace
      year={game.date.year} month={game.date.month} setting={night?.setting ?? null} hall={night?.hall ?? []} people={people}
      turns={turns} pending={pending || ''} live={live} notice={top === 'face' ? rows : null}
      input={input} composerDisabled={busy || game.running} sendDisabled={busy || game.running || !input.trim()}
      scrollRef={scroll} onScroll={() => {
        const element = scroll.current;
        if (element) follow.current = element.scrollHeight - element.scrollTop - element.clientHeight < 70;
      }}
      onInput={setInput} onSay={words => void action({ action: 'say', words })} onDismiss={() => void action({ action: 'dismiss' })}
      onMenu={() => void action({ action: 'menu' })}
      onRoster={() => setPanel(panel === 'roster' ? null : 'roster')}
      onOrders={() => setPanel(panel === 'orders' ? null : 'orders')}
      onHistory={() => setPanel(panel === 'history' ? null : 'history')}
      onSettings={() => setPanel(panel === 'settings' ? null : 'settings')}
      drawer={recordDrawer}
    />
    {historicalGazette}
  </>;

  return <>
    <DeskStudy
    year={game.date.year} month={game.date.month}
    audienceDisabled={deskActionDisabled} monthDisabled={deskActionDisabled}
    rosterOpen={panel === 'roster'} petitionCount={game.petitions.length}
    gazetteDisabled={month || gazettes.length === 0} unhandledMonthly={month ? [] : game.unhandled_monthly}
    nightUnhandled={night?.result === 'unhandled'} notice={top === 'face' ? notice : null}
    petitions={game.petitions} returned={game.returned_petitions} choosing={choosing}
    menuOpen={panel === 'menu'} petitionsOpen={panel === 'petitions'} drawer={recordDrawer}
    closed={month} yearTag={month && !game.petitions.some(petition => petition.blocking)}
    waitingStatus={month && game.running && !game.petitions.length && !monthGazette && !game.failure}
    rescripts={month && game.pending?.action !== 'month' && !game.failure ? game.petitions : []}
    gazette={month && monthGazette ? {
      text: monthGazette, streaming: !monthGazetteRecord && Boolean(liveGazette),
      masthead: gazetteMasthead(game.date.year, game.date.month), dismissDisabled: true,
      onDismiss: () => undefined,
    } : null}
    onOpenAudience={() => void action({ action: 'open' })}
    onToggleRoster={() => setPanel(panel === 'roster' ? null : 'roster')}
    onOpenGazette={() => { if (gazettes.length) { setReading({ navigation: snapshot.navigation, page: gazettes.length - 1 }); setPanel(null); } }}
    onToggleHistory={() => setPanel(panel === 'history' ? null : 'history')}
    onMonth={() => void action({ action: 'month' })}
    onTogglePetitions={() => setPanel(panel === 'petitions' ? null : 'petitions')}
    onChoose={(petition, option) => void action({ action: 'choose', petition, option })}
    onClose={() => setPanel(null)}
    onToggleMenu={() => setPanel(panel === 'menu' ? null : 'menu')}
    onSettings={() => setPanel('settings')}
    onMainMenu={() => void action({ action: 'menu' })}
    onOrders={() => setPanel('orders')}
    />
    {historicalGazette}
  </>;
}

createRoot(document.getElementById('root')!).render(<App />);
