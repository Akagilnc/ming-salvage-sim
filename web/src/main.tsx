import React from 'react';
import { createRoot } from 'react-dom/client';
import { EventStreamContentType, fetchEventSource } from '@microsoft/fetch-event-source';
import { act, disconnected, records, request } from './api';
import { AudienceClosed, AudienceComposer, AudienceFace, AudienceHeader, HallHead } from './components/audienceFace';
import { canAskWang, DeskModal, deskReplies, type Drafts, totalSpend, formatMingDate, formatTaels, type DeskTarget } from './components/deskDocument';
import { CenterModal, DeskFurniture, DeskMenu, type Situation, WaitingSlip } from './components/deskStudy';
import { FailureRow, RequestNote } from './components/failureRow';
import { MenuPage } from './components/menuPage';
import { panelTitle, RecordDrawer } from './components/recordDrawer';
import { EmperorLine, lastSpeaker, sceneBlocks, Turns } from './components/scrollMessages';
import type { Action, AskTopic, Desk, Panel, Records, Snapshot, TextUpdate } from './types';
import './styles.css';

// Owns the event stream and the text it carries: a new chunk re-renders this component and what `children` returns, nothing above it.
function Stream(props: {
  onState: (value: Snapshot) => void;
  onHall: (hall: string[]) => void;
  onDesk: (desk: Desk) => void;
  onError: (message: string) => void;
  children: (delta: string) => React.ReactNode;
}) {
  const [delta, setDelta] = React.useState('');
  const onState = React.useEffectEvent(props.onState);
  const onHall = React.useEffectEvent(props.onHall);
  const onDesk = React.useEffectEvent(props.onDesk);
  const onError = React.useEffectEvent(props.onError);
  React.useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    function connected() {
      window.clearTimeout(timer);
      timer = undefined;
      onError('');
    }
    void fetchEventSource('/stream', {
      fetch: request, signal: controller.signal, openWhenHidden: true,
      async onopen(response) {
        const contentType = response.headers.get('content-type');
        if (!response.ok || !contentType?.startsWith(EventStreamContentType)) {
          throw new Error(`Expected content-type to be ${EventStreamContentType}, Actual: ${contentType}`);
        }
        connected();
      },
      onmessage({ event, data }) {
        connected();
        if (event === 'state') {
          const value = JSON.parse(data) as Snapshot;
          setDelta(value.game?.running ? value.game.live.delta ?? '' : '');
          void onState(value);
        } else if (event === 'delta') {
          const { text } = JSON.parse(data) as { text: TextUpdate };
          setDelta(previous => typeof text === 'string' ? previous + text : text.replace);
        } else if (event === 'desk') {
          onDesk(JSON.parse(data) as Desk);
        } else if (event === 'hall') {
          const hall = JSON.parse(data) as string[];
          onHall(hall);
        }
      },
      onclose() { throw new Error(disconnected); }, // Reconnect on EOF, as EventSource did.
      onerror() {
        if (timer === undefined) {
          timer = window.setTimeout(() => {
            timer = undefined;
            onError(disconnected);
          }, 3000);
        }
      },
    });
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, []);
  return props.children(delta);
}

function recentSituations(pending: Desk['matters'], replies: ReturnType<typeof deskReplies>): Situation[] {
  return [
    ...pending.map(({ id, title: name }): Situation => ({
      kind: 'matter', id: `matter-${id}`, name, target: { kind: 'matter', id },
    })),
    ...replies.map(({ id, label: name }): Situation => ({
      kind: 'echo', id, name, target: { kind: 'echo', id },
    })),
  ];
}

function useSettlingSince(snapshot: Snapshot | null, settling: boolean) {
  const date = snapshot?.game?.desk.date;
  const key = date ? `ming:settling:${snapshot?.save ?? ''}:${date.year}-${date.month}` : null;
  const [since, setSince] = React.useState(0);
  React.useLayoutEffect(() => {
    if (!key) return;
    let start = Date.now();
    try {
      if (!settling) {
        sessionStorage.removeItem(key);
        return;
      }
      const stored = Number(sessionStorage.getItem(key));
      if (Number.isFinite(stored) && stored > 0) start = stored;
      else sessionStorage.setItem(key, String(start));
    } catch {
      // Keep timing within this page when storage is unavailable.
    }
    if (settling) setSince(start);
  }, [key, settling]);
  return since;
}

export function App() {
  const [snapshot, setSnapshot] = React.useState<Snapshot | null>(null);
  const [book, setBook] = React.useState<Records>({ entities: [], facts: [] });
  const [error, setError] = React.useState('');
  const [streamError, setStreamError] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const previous = React.useRef<Snapshot | null>(null);
  const refreshing = React.useRef(0);
  // A later navigation supersedes action effects even when it selects the same save.
  const navigation = React.useRef(0);
  const [drafts, setDrafts] = React.useState<Drafts>({});
  const [choosePending, setChoosePending] = React.useState(false);
  // A 204 can precede the desk stream, even after the user discards or changes drafts.
  const [accepted, setAccepted] = React.useState<Record<string, number>>({});
  const [pendingWords, setPendingWords] = React.useState('');
  const [askTopic, setAskTopic] = React.useState<AskTopic | null>(null);
  const [input, setInput] = React.useState('');
  const [confirmMonth, setConfirmMonth] = React.useState(false);
  const [panel, selectPanel] = React.useState<Panel>(null);
  const [deskTarget, setDeskTarget] = React.useState<DeskTarget>();
  function setPanel(next: Panel, target?: DeskTarget) {
    setDeskTarget(target);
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
      const closed = value.game?.night;
      // A failed last turn is reported on the desk instead (ADR 0158, 2026-12-07).
      if (before?.navigation === value.navigation && before.game?.face === 'audience' && value.game?.face !== 'audience'
        && closed?.closed && closed.id === before.game.night?.id && closed.id !== dismissed.current && !value.game?.reported) {
        setLingering({ navigation: value.navigation, night: closed.id });
      }
      if (before?.navigation !== value.navigation || (before?.game?.face === 'audience' && value.game?.face !== 'audience')) {
        setAskTopic(null);
      }
      if (before?.navigation !== value.navigation) {
        setLingering(null);
        setBook({ entities: [], facts: [] });
        setPendingWords(''); setBusy(false);
        selectPanel(null);
        setInput(''); setError('');
        setDeskTarget(undefined);
      }
      const date = value.game?.desk.date;
      if (before?.navigation !== value.navigation || before?.game?.desk.date.month !== date?.month ||
          before?.game?.desk.date.year !== date?.year) {
        setAccepted({});
        setDrafts({});
      }
      previous.current = value;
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
  const onDesk = (desk: Desk) => setSnapshot(value => value?.game ? { ...value, game: { ...value.game, desk } } : value);

  async function action(value: Action, onRejected?: () => void): Promise<boolean> {
    const navigating = ['new', 'continue', 'load', 'menu'].includes(value.action);
    const owner = navigating ? ++navigation.current : navigation.current;
    let shared = previous.current?.navigation ?? 0;
    setError('');
    const petition = value.action === 'choose' ? value.petition : undefined;
    if (petition) setChoosePending(true);
    else if (value.action !== 'dismiss' && value.action !== 'menu') setBusy(true);
    if (value.action === 'say') { setPendingWords(value.words ?? ''); follow.current = true; }
    const night = value.action === 'dismiss' ? previous.current?.game?.night?.id ?? null : null;
    if (value.action === 'dismiss') {
      // One 散夜 per night: a repeated click joins the request already sent for it.
      if (night !== null && dismissed.current === night) return false;
      dismissed.current = night;
    }
    try {
      const result = await act(value);
      if (navigating) shared = result.navigation ?? shared;
      if (owner !== navigation.current || (previous.current?.navigation ?? 0) > shared) return false;
      if (value.action === 'open') follow.current = true;
      if (value.action === 'settings') setPanel(null);
      return true;
    } catch (reason) {
      onRejected?.();
      // A 散夜 that never took effect leaves the night to whoever closes it next.
      if (value.action === 'dismiss' && dismissed.current === night) dismissed.current = null;
      if (owner === navigation.current && previous.current?.navigation === shared) setError((reason as Error).message);
      return false;
    }
    finally {
      if (petition) setChoosePending(false);
      if (owner === navigation.current && previous.current?.navigation === shared && !petition && value.action !== 'dismiss') {
        setBusy(false);
      }
    }
  }

  const stream = { onState: refresh, onHall, onDesk, onError: setStreamError };

  const settling = snapshot?.game?.face === 'month' && !snapshot.game.desk.filled;
  const settlingSince = useSettlingSince(snapshot, settling);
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
  const deskActionDisabled = acting || settling || choosePending;
  const turns = night?.turns ?? [];
  const hall = night?.hall ?? [];
  const people = book.entities.filter(entity => entity.kind === 'person');
  const matters = game.desk.matters.map(matter => ({
    ...matter,
    petitions: matter.petitions.map(p => p.choice === null && Object.hasOwn(accepted, p.id)
      ? { ...p, choice: accepted[p.id] } : p),
  }));
  const pendingMatters = matters.map(matter => ({
    ...matter, petitions: matter.petitions.filter(p => p.choice === null),
  })).filter(matter => matter.petitions.length);
  const pendingPapers = pendingMatters.flatMap(m => m.petitions);
  const replies = deskReplies(game.desk);
  const situations = recentSituations(pendingMatters, replies);
  const drawerOpen = panelTitle(panel) !== null;
  const committed = totalSpend(matters.flatMap(matter =>
    matter.petitions.flatMap(p => p.choice === null ? [] : [p.options[p.choice]])));
  const count = pendingPapers.length;
  const top = drawerOpen ? 'drawer' : onScroll ? 'face' : panel === 'menu' ? 'menu' : panel === 'petitions' ? 'petitions' : 'face';
  // The chat row is the audience. Every other landing uses the desk row.
  const form = onScroll ? 'chat-system-note danger chat-failure-note' : 'p-sysline';
  const toggle = (name: Panel) => () => setPanel(panel === name ? null : name);
  const mainMenu = () => void action({ action: 'menu' });
  const retry = () => void action({ action: 'retry' });
  async function discard() {
    const failure = game.failure;
    if (failure?.action !== 'say') return;
    const words = failure.payload.words;
    const ok = await action({ action: 'discard', turn_id: failure.payload.turn_id });
    if (ok && words) setInput(current => current || words);
  }
  const closePanel = () => setPanel(null);
  async function onChoose(petition: string, option: number, note?: string) {
    if (!await action({ action: 'choose', petition, option, ...(note ? { note } : {}) })) return false;
    setAccepted(current => ({ ...current, [petition]: option }));
    return true;
  }
  const rows = <>
    {game.failure && <FailureRow item={game.failure} retryable disabled={acting} onRetry={retry} onDiscard={() => void discard()} form={form} />}
    {!audience && !month && game.reported && <FailureRow item={game.reported} retryable={false} disabled={false} onRetry={retry} form={form} />}
    <RequestNote streamError={streamError} error={error} form={form} />
  </>;
  // The slot wraps every landing except the audience log, where the rows stay bare.
  const notice = <div className="notice-slot">{rows}</div>;
  const pending = game.pending?.payload.words || pendingWords || game.failure?.payload.words;
  const scenes = turns.map(turn => sceneBlocks(turn.scene));
  const said = <><Turns turns={turns} scenes={scenes} />{pending && <EmperorLine text={pending} />}</>;
  const finishedSpeaker = lastSpeaker(scenes.flat(), hall);
  const onOpenAudience = () => { closePanel(); return action({ action: 'open' }); };
  const canAsk = canAskWang(game.desk, acting, settling);
  async function onAskWang({ label, excerpt }: AskTopic) {
    setAskTopic({ label: [...label.trim()].slice(0, 120).join(''), excerpt: [...excerpt.trim()].slice(0, 2500).join('') });
    if (!await onOpenAudience() && previous.current?.navigation === snapshot?.navigation) setAskTopic(null);
  }
  async function onSay(words: string, publicDecree = false) {
    setAskTopic(null);
    await action({ action: 'say', words, public_decree: publicDecree, ...(askTopic ? { context: askTopic } : {}) }, () => {
      if (previous.current?.navigation !== snapshot?.navigation || previous.current?.game?.face !== 'audience') return;
      setPendingWords('');
      setInput(current => current || words);
      setAskTopic(askTopic);
    });
  }
  function onMonth() {
    if (count) setConfirmMonth(true);
    else advanceMonth();
  }
  function advanceMonth() {
    setConfirmMonth(false);
    // The player just pressed it: settlement progress and arriving papers show in this dialog.
    setPanel('petitions');
    void action({ action: 'month' });
  }
  const waitingPeople = game.waiting_people ?? [];
  const waitingNote = waitingPeople.length ? `${waitingPeople.join("、")}候见` : "";
  const plaqueDate = game.desk.date;
  const furniture = <DeskFurniture
    treasury={game.treasury} committed={committed} detail={game.treasury_detail} waitingNote={waitingNote}
    eras={game.eras} year={plaqueDate.year} month={plaqueDate.month}
    settling={settling} situations={situations} nightUnhandled={night?.result === 'unhandled'}
    audienceDisabled={!canAsk} onAskWang={onAskWang} rosterOpen={panel === 'roster'} petitionCount={count}
    monthDisabled={deskActionDisabled}
    onToggleMenu={toggle('menu')} onOpenAudience={onOpenAudience} onToggleRoster={toggle('roster')}
    onTogglePetitions={toggle('petitions')} onJump={target => setPanel('petitions', target)}
    onToggleHistory={toggle('history')} onMonth={onMonth}
  />;
  const recordDrawer = <RecordDrawer
    panel={panel} alert={top === 'drawer' ? notice : null} snapshot={snapshot} book={book} people={people}
    hall={hall} audience={audience} busy={acting} setPanel={setPanel} onAction={action}
  />;
  const deskMenu = panel === 'menu' ? <DeskMenu
    notice={top === 'menu' ? notice : null} onSettings={() => setPanel('settings')} onMainMenu={mainMenu}
    onOrders={() => setPanel('orders')} onClose={closePanel} /> : null;
  const layers = <>{recordDrawer}{deskMenu}{panel === 'petitions' && <DeskModal
    onAskWang={onAskWang} people={people} acting={acting} onOpenAudience={onOpenAudience} onMonth={onMonth}
    drafts={drafts} setDrafts={setDrafts} replies={replies} eras={game.eras}
    settlingSince={settlingSince} target={deskTarget} treasury={game.treasury} committed={committed} desk={{ ...game.desk, matters }} settling={settling} running={game.running} pendingPapers={pendingPapers} choosePending={choosePending}
    notice={top === 'petitions' ? notice : null} onChoose={onChoose} onClose={closePanel} />}</>;
  const header = <AudienceHeader
    year={game.date.year} month={game.date.month} onMenu={mainMenu} onRoster={toggle('roster')}
    onOrders={toggle('orders')} onHistory={toggle('history')} onSettings={toggle('settings')} />;
  const hallHead = <HallHead setting={night?.setting ?? null} year={game.date.year} month={game.date.month} />;
  const foot = <>
    {top === 'face' ? rows : null}
    {closedScroll ? <AudienceClosed onLeave={() => { closePanel(); setLingering(null); }} /> : <AudienceComposer
      input={input} composerDisabled={acting} sendDisabled={acting || !input.trim()}
      dismissDisabled={acting} waitingPeople={waitingPeople.filter(name => !hall.includes(name))}
      onRoster={toggle('roster')}
      askTopic={askTopic} onClearAskTopic={() => setAskTopic(null)}
      onInput={setInput} onSay={onSay} onDismiss={() => { closePanel(); void action({ action: 'dismiss' }); }} />}
  </>;
  return <Stream {...stream}>{delta => {
    const stats = game.reign_stats;
    if (game.game_over) return <section className="fullscreen-layer" role="dialog" aria-modal="true" aria-label="终局">
      <div className="fullscreen-scrim" />
      <div className="fullscreen-modal modal-bg-state" style={{ display: 'flex', flexDirection: 'column' }}>
        <article className="decision-document modal-scroll" style={{ margin: 'auto' }}>
          <div className="decision-head">
            <span className="decision-kicker">{game.game_over.ending}</span>
            <h2 className="decision-title">{game.game_over.title}</h2>
          </div>
          <p className="decision-document-section">{game.game_over.epitaph}</p>
          {stats && <p className="reign-stats">
            在位 {stats.months} 个月 · 批红 {stats.approved} 疏 · 留中 {stats.held} 疏 · 改票 {stats.returned} 疏 · 强颁 {stats.forced} 次 · 召对 {stats.audiences} 场
          </p>}
          <p>{game.date.year} 年 {game.date.month} 月 · {formatMingDate(game.eras, game.date.year, game.date.month)}
            {game.treasury?.国库 != null && ` · 太仓 ${formatTaels(game.treasury.国库)}`}
            {game.treasury?.内库 != null && ` · 内库 ${formatTaels(game.treasury.内库)}`}</p>
          <RequestNote streamError={streamError} error={error} form="p-sysline" />
          <footer className="game-over-actions">
            <button className="primary-action" onClick={() => void action({ action: "new" })}>新开一局</button>
            <button className="secondary-action" onClick={mainMenu}>回主菜单</button>
          </footer>
        </article>
      </div>
    </section>;
    if (onScroll) return <AudienceFace
      header={header} hallHead={hallHead} said={said} foot={foot} drawer={recordDrawer}
      live={audience ? delta : ''} waitingReply={audience && acting && !delta} names={hall} people={people}
      finishedSpeaker={finishedSpeaker} follow={follow} />;
    return <>
      <main className="game-shell" inert={confirmMonth}>
        <div className="hud2-stage">
          {furniture}
          {month && game.running ? <WaitingSlip /> : null}
          <div className="hud2-sysslot">{top === 'face' ? notice : null}</div>
        </div>
        {layers}
      </main>
      {confirmMonth && <CenterModal title={`尚有 ${count} 件未批，过月后按留中处理。确认过月？`} onClose={() => setConfirmMonth(false)}>
        <div className="game-menu">
          <div className="menu-row">
            <button type="button" className="menu-btn primary" disabled={deskActionDisabled} onClick={advanceMonth}>确认过月</button>
            <button type="button" className="menu-btn" autoFocus onClick={() => setConfirmMonth(false)}>再看看</button>
          </div>
        </div>
      </CenterModal>}
    </>;
  }}</Stream>;
}

createRoot(document.getElementById('root')!).render(<App />);
