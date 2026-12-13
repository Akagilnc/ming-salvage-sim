import React from 'react';
import { createRoot } from 'react-dom/client';
import { fetchEventSource } from '@microsoft/fetch-event-source';
import { act, disconnected, records, request } from './api';
import { AudienceClosed, AudienceComposer, AudienceFace, AudienceHeader, HallPane } from './components/audienceFace';
import { DecisionPage, DeskFurniture, DeskMenu, PetitionsModal, ReadingFurniture, WaitingSlip } from './components/deskStudy';
import { FailureRow, RequestNote } from './components/failureRow';
import { gazetteMasthead, gazetteRecordMasthead, SettlementGazettePanel } from './components/gazetteDocument';
import { MenuPage } from './components/menuPage';
import { panelTitle, RecordDrawer } from './components/recordDrawer';
import { EmperorLine, lastSpeaker, sceneBlocks, Turns } from './components/scrollMessages';
import type { Action, Panel, Records, Snapshot, TextUpdate } from './types';
import './styles.css';

type LiveText = { delta: string; gazette: string };

// Owns the event stream and the text it carries: a new chunk re-renders this component and what `children` returns, nothing above it.
function Stream(props: {
  onState: (value: Snapshot) => void;
  onHall: (hall: string[]) => void;
  onError: (message: string) => void;
  children: (text: LiveText) => React.ReactNode;
}) {
  const [delta, setDelta] = React.useState('');
  const [gazette, setGazette] = React.useState('');
  const onState = React.useEffectEvent(props.onState);
  const onHall = React.useEffectEvent(props.onHall);
  const onError = React.useEffectEvent(props.onError);
  React.useEffect(() => {
    const controller = new AbortController();
    void fetchEventSource('/stream', {
      fetch: request, signal: controller.signal, openWhenHidden: true,
      onmessage({ event, data }) {
        if (event === 'state') {
          const value = JSON.parse(data) as Snapshot;
          setDelta(value.game?.running ? value.game.live.delta ?? '' : '');
          setGazette(value.game?.running ? value.game.live.gazette ?? '' : '');
          void onState(value);
        } else if (event === 'delta') {
          const { text } = JSON.parse(data) as { text: TextUpdate };
          setDelta(previous => typeof text === 'string' ? previous + text : text.replace);
        } else if (event === 'gazette') {
          const chunk = JSON.parse(data) as TextUpdate;
          setGazette(text => typeof chunk === 'string' ? text + chunk : chunk.replace);
        } else if (event === 'hall') {
          const hall = JSON.parse(data) as string[];
          onHall(hall);
        }
      },
      onclose() { throw new Error(disconnected); }, // Reconnect on EOF, as EventSource did.
      onerror(reason: Error) { onError(reason.message); },
    });
    return () => controller.abort();
  }, []);
  return props.children({ delta, gazette });
}

export function App() {
  const [snapshot, setSnapshot] = React.useState<Snapshot | null>(null);
  const [book, setBook] = React.useState<Records>({ entities: [], facts: [] });
  const [error, setError] = React.useState('');
  const [streamError, setStreamError] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [reading, setReading] = React.useState<{ navigation: number; page: number | 'latest' } | null>(null);
  const previous = React.useRef<Snapshot | null>(null);
  const refreshing = React.useRef(0);
  // A later navigation supersedes action effects even when it selects the same save.
  const navigation = React.useRef(0);
  const [choosing, setChoosing] = React.useState<Set<string>>(new Set());
  const [pendingWords, setPendingWords] = React.useState('');
  const [input, setInput] = React.useState('');
  const [panel, selectPanel] = React.useState<Panel>(null);
  function setPanel(next: Panel) {
    setError(''); selectPanel(next);
  }
  const follow = React.useRef(true);
  // A night the scene model closed stays on its scroll until the player leaves it; 散夜 leaves at once. Not kept across reloads.
  const [lingering, setLingering] = React.useState<{ navigation: number; night: string } | null>(null);
  const dismissed = React.useRef<string | null>(null);

  async function refresh(value: Snapshot) {
    const request = ++refreshing.current;
    try {
      const before = previous.current;
      if (before?.navigation === value.navigation && before?.game && value.game
        && (before.game.date.year !== value.game.date.year || before.game.date.month !== value.game.date.month)) {
        setReading({ navigation: value.navigation, page: 'latest' });
        if (panel) setPanel(null);
      }
      const closed = value.game?.night;
      // A failed last turn is reported on the desk instead (ADR 0158, 2026-12-07).
      if (before?.navigation === value.navigation && before.game?.face === 'audience' && value.game?.face !== 'audience'
        && closed?.closed && closed.id === before.game.night?.id && closed.id !== dismissed.current && !value.game?.reported) {
        setLingering({ navigation: value.navigation, night: closed.id });
      }
      if (before?.navigation !== value.navigation) {
        setLingering(null);
        setBook({ entities: [], facts: [] });
        setPendingWords(''); setBusy(false);
        selectPanel(null); setReading(current => current?.navigation === value.navigation ? current : null); setInput(''); setError('');
        setChoosing(new Set());
      } else if (choosing.size) {
        // A 204 accepts the choice; only the stream removes the old buttons.
        setChoosing(current => new Set([...current].filter(id => value.game?.petitions.some(p => p.id === id))));
      }
      previous.current = value;
      setStreamError('');
      // Apply stream state in arrival order; a later hall event must not be
      // overwritten when this state's slower records request finishes.
      setSnapshot(value);
      if (!value.game?.running) setPendingWords('');
      const contents = value.save ? await records() : { entities: [], facts: [] };
      if (request !== refreshing.current) return;
      setBook(contents);
    } catch (reason) {
      // Only the current refresh owns either results or errors on this page.
      if (request === refreshing.current) setError((reason as Error).message);
    }
  }

  const onHall = (hall: string[]) => setSnapshot(value => value?.game?.night ? {
    ...value, game: { ...value.game, night: { ...value.game.night, hall } },
  } : value);

  async function action(value: Action) {
    const navigating = ['new', 'continue', 'load', 'menu'].includes(value.action);
    const owner = navigating ? ++navigation.current : navigation.current;
    let shared = previous.current?.navigation ?? 0;
    setError('');
    const petition = value.action === 'choose' ? value.petition : undefined;
    if (petition) {
      if (choosing.has(petition)) return;
      setChoosing(current => new Set(current).add(petition));
    }
    else if (value.action !== 'dismiss' && value.action !== 'menu') setBusy(true);
    if (value.action === 'say') { setPendingWords(value.words ?? ''); follow.current = true; }
    const night = value.action === 'dismiss' ? previous.current?.game?.night?.id ?? null : null;
    if (value.action === 'dismiss') {
      // One 散夜 per night: a repeated click joins the request already sent for it.
      if (night !== null && dismissed.current === night) return;
      dismissed.current = night;
    }
    try {
      const result = await act(value);
      if (navigating) shared = result.navigation ?? shared;
      if (owner !== navigation.current || (previous.current?.navigation ?? 0) > shared) return;
      if (value.action === 'open') follow.current = true;
      if (value.action === 'settings') setPanel(null);
      if (value.action === 'new' || value.action === 'continue' || value.action === 'load') { setPanel(null); setReading(value.action === 'new' ? { navigation: shared, page: 'latest' } : null); }
    } catch (reason) {
      // A 散夜 that never took effect leaves the night to whoever closes it next.
      if (value.action === 'dismiss' && dismissed.current === night) dismissed.current = null;
      if (petition && previous.current?.navigation === shared) {
        setChoosing(current => new Set([...current].filter(id => id !== petition)));
      }
      if (owner === navigation.current && previous.current?.navigation === shared) setError((reason as Error).message);
    }
    finally {
      if (owner !== navigation.current || previous.current?.navigation !== shared) return;
      if (!petition && value.action !== 'dismiss') setBusy(false);
    }
  }

  const stream = { onState: refresh, onHall, onError: setStreamError };

  if (!snapshot) return <Stream {...stream}>
    {() => <div className="loading-screen"><div className="loading-panel"><p>{streamError || '正在打开…'}</p></div></div>}
  </Stream>;
  if (!snapshot.game) return <Stream {...stream}>
    {() => <MenuPage snapshot={snapshot} onAction={action} busy={busy} alert={<RequestNote streamError={streamError} error={error} form="request-error" />} panel={panel} setPanel={setPanel} />}
  </Stream>;

  const game = snapshot.game;
  const acting = busy || game.running;
  const night = game.night;
  const audience = game.face === 'audience';
  const closedScroll = !audience && lingering?.navigation === snapshot.navigation
    && game.night?.closed === true && game.night.id === lingering.night;
  const onScroll = audience || closedScroll;
  const month = game.face === 'month';
  const deskActionDisabled = acting || month;
  const turns = night?.turns ?? [];
  const hall = night?.hall ?? [];
  const people = book.entities.filter(entity => entity.kind === 'person');
  const affairs = book.entities.filter(entity => entity.kind === 'affair').map(entity => ({ id: entity.id, name: entity.key }));
  const gazetteRecords = [
    ...book.entities.filter(entity => entity.kind === 'gazette').map(entity => entity.data),
    ...book.facts.filter(fact => fact.kind === 'gazette').map(fact => fact.detail),
  ];
  const gazettes = gazetteRecords.map(record => String(record.text ?? ''));
  const monthGazetteRecord = gazetteRecords.find(record => {
    const date = record.date as typeof game.date | undefined;
    return date?.year === game.date.year && date.month === game.date.month;
  });
  const readingPage = reading?.navigation === snapshot.navigation ? reading.page : null;
  const drawerOpen = panelTitle(panel) !== null;
  const rescripts = month && game.pending?.action !== 'month' && !game.failure ? game.petitions : [];
  // Drawer and the menu popover sit above the rescript page, which sits above petitions and the stage.
  const top = drawerOpen ? 'drawer' : onScroll ? 'face' : panel === 'menu' ? 'menu' : rescripts.length > 0 ? 'rescript' : panel === 'petitions' ? 'petitions' : 'face';
  // The chat row is the audience with no issue open. Every other landing uses the desk row.
  const form = onScroll && readingPage === null ? 'chat-system-note danger chat-failure-note' : 'p-sysline';
  const toggle = (name: Panel) => () => setPanel(panel === name ? null : name);
  const mainMenu = () => void action({ action: 'menu' });
  const retry = () => void action({ action: 'retry' });
  const closePanel = () => setPanel(null);
  const onChoose = (petition: string, option: number) => void action({ action: 'choose', petition, option });
  const rows = <>
    {game.failure && <FailureRow item={game.failure} retryable disabled={acting} onRetry={retry} form={form} />}
    {!audience && !month && game.reported && <FailureRow item={game.reported} retryable={false} disabled={false} onRetry={retry} form={form} />}
    <RequestNote streamError={streamError} error={error} form={form} />
  </>;
  // The slot wraps every landing except the audience log, where the rows stay bare.
  const notice = <div className="notice-slot">{rows}</div>;
  const pending = game.pending?.payload.words || pendingWords || game.failure?.payload.words;
  const scenes = turns.map(turn => sceneBlocks(turn.scene));
  const said = <><Turns turns={turns} scenes={scenes} />{pending && <EmperorLine text={pending} />}</>;
  const finishedSpeaker = lastSpeaker(scenes.flat(), hall);
  const furniture = <DeskFurniture
    year={game.date.year} month={game.date.month}
    yearTag={month && !game.petitions.some(petition => petition.blocking)}
    rescriptsPresent={rescripts.length > 0} affairs={affairs}
    unhandledMonthly={month ? [] : game.unhandled_monthly} nightUnhandled={night?.result === 'unhandled'}
    audienceDisabled={deskActionDisabled} rosterOpen={panel === 'roster'} petitionCount={game.petitions.length}
    gazetteDisabled={month || gazettes.length === 0} monthDisabled={deskActionDisabled} closed={month}
    onToggleMenu={toggle('menu')} onOpenAudience={() => void action({ action: 'open' })} onToggleRoster={toggle('roster')}
    onTogglePetitions={toggle('petitions')}
    onOpenGazette={() => { if (gazettes.length) { setReading({ navigation: snapshot.navigation, page: gazettes.length - 1 }); setPanel(null); } }}
    onToggleHistory={toggle('history')} onMonth={() => void action({ action: 'month' })}
  />;
  const plaque = <ReadingFurniture year={game.date.year} month={game.date.month} onToggleMenu={toggle('menu')} />;
  const recordDrawer = <RecordDrawer
    panel={panel} alert={top === 'drawer' ? notice : null} snapshot={snapshot} book={book} people={people}
    audience={audience} busy={acting} navigation={snapshot.navigation} month={month}
    gazettes={gazettes} setPanel={setPanel} setReading={setReading} onAction={action}
  />;
  const decisionPage = rescripts.length > 0 ? <DecisionPage
    year={game.date.year} month={game.date.month} petitions={rescripts} choosing={choosing}
    notice={top === 'rescript' ? notice : null} onChoose={onChoose} onToggleMenu={toggle('menu')} /> : null;
  const deskMenu = panel === 'menu' ? <DeskMenu
    notice={top === 'menu' ? notice : null} onSettings={() => setPanel('settings')} onMainMenu={mainMenu}
    onOrders={() => setPanel('orders')} onClose={closePanel} /> : null;
  const petitionsModal = panel === 'petitions' && rescripts.length === 0 ? <PetitionsModal
    year={game.date.year} month={game.date.month} count={game.petitions.length}
    petitions={game.petitions} returned={game.returned_petitions} choosing={choosing}
    notice={top === 'petitions' ? notice : null} onChoose={onChoose} onClose={closePanel} /> : null;
  const layers = <>{decisionPage}{recordDrawer}{deskMenu}{petitionsModal}</>;
  const readingMenu = panel === 'menu' ? <DeskMenu notice={notice} onMainMenu={mainMenu} onClose={closePanel} /> : null;
  const header = <AudienceHeader
    year={game.date.year} month={game.date.month} onMenu={mainMenu} onRoster={toggle('roster')}
    onOrders={toggle('orders')} onHistory={toggle('history')} onSettings={toggle('settings')} />;
  const hallPane = <HallPane setting={night?.setting ?? null} year={game.date.year} month={game.date.month} hall={hall} />;
  const foot = <>
    {top === 'face' ? rows : null}
    {closedScroll ? <AudienceClosed onLeave={() => setLingering(null)} /> : <AudienceComposer
      input={input} composerDisabled={acting} sendDisabled={acting || !input.trim()}
      onInput={setInput} onSay={words => void action({ action: 'say', words })} onDismiss={() => void action({ action: 'dismiss' })} />}
  </>;
  const readingSheet = (text: string, streaming: boolean, record: Record<string, unknown> | undefined) => <SettlementGazettePanel
    text={text} streaming={streaming}
    // The plaque shows the present month. The masthead shows the issue's own date.
    masthead={gazetteRecordMasthead(record)}
    dismissDisabled={false} onDismiss={() => setReading(null)} alert={panel === 'menu' ? null : notice} />;
  // A settled issue is built here, once per App render. Only the sheet that is still being written is built per chunk.
  const settledText = readingPage === 'latest' ? gazettes.at(-1) : readingPage === null ? undefined : gazettes[readingPage];
  const settledRecord = readingPage === 'latest'
    ? gazetteRecords.find(record => record.text === settledText)
    : readingPage === null ? undefined : gazetteRecords[readingPage];
  const settledSheet = settledText == null ? null : readingSheet(settledText, false, settledRecord);
  const monthMasthead = gazetteMasthead(game.date.year, game.date.month);

  return <Stream {...stream}>{text => {
    const sheet = readingPage === 'latest' && text.gazette
      ? readingSheet(text.gazette, true, gazetteRecords.find(record => record.text === text.gazette))
      : settledSheet;
    if (!month && sheet) return <main className="game-shell">
      <div className="hud2-stage">{plaque}</div>
      {sheet}
      {readingMenu}
    </main>;
    if (onScroll) return <AudienceFace
      header={header} hall={hallPane} said={said} foot={foot} drawer={recordDrawer}
      live={audience ? text.delta : ''} names={hall} people={people}
      finishedSpeaker={finishedSpeaker} follow={follow} />;
    const monthGazette = String(monthGazetteRecord?.text ?? text.gazette);
    const monthSheet = Boolean(month && monthGazette);
    return <main className="game-shell">
      <div className="hud2-stage">
        {furniture}
        {month && game.running && !game.petitions.length && !monthGazette && !game.failure ? <WaitingSlip /> : null}
        <div className="hud2-sysslot">{top === 'face' && !monthSheet ? notice : null}</div>
      </div>
      {monthSheet ? <SettlementGazettePanel
        text={monthGazette} streaming={!monthGazetteRecord && Boolean(text.gazette)}
        masthead={monthMasthead} dismissDisabled={true}
        onDismiss={() => undefined} alert={top === 'face' ? notice : null} /> : null}
      {layers}
    </main>;
  }}</Stream>;
}

createRoot(document.getElementById('root')!).render(<App />);
