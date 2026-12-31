import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react';
import type { AskTopic, Desk, Entity, Era, Matter, Petition, PetitionOption, Snapshot, Treasury } from '../types';
import { glossaryText } from './glossaryText';
import { officeLine } from './recordDrawer';
import { MarkdownText } from './markdownText';

export function formatTaels(amount: number): string {
  if (Math.round(amount) === 0 || Math.abs(amount) >= 10000) return `${(amount / 10000).toFixed(1)} 万两`;
  return `${Math.round(amount)} 两`;
}

export function totalSpend(options: PetitionOption[]) {
  const total: Record<Treasury, number> = { 国库: 0, 内库: 0 };
  for (const { cost_wan } of options) {
    total.国库 += (cost_wan?.国库 ?? 0) * 10000;
    total.内库 += (cost_wan?.内库 ?? 0) * 10000;
  }
  return total;
}

export function treasuryDisplay(account: Treasury, balance: number, committed: number, preview = false) {
  const warning = (account === '国库' && balance <= 0) || (committed > 0 && committed > balance);
  const wan = (taels: number) => Number((taels / 10000).toFixed(1));
  return {
    label: account === '国库' ? '太仓' : account,
    className: warning ? 'treasury-warning' : undefined,
    summary: committed > 0 ? `${preview ? '含拟选' : '已批出'} ${wan(committed)} 万 · 余约 ${wan(balance - committed)} 万` : '',
  };
}

function Balance({ account, amount, committed, draft = 0 }: { account: Treasury; amount: number; committed: number; draft?: number }) {
  const Tag = account === '国库' ? 'b' : 'span';
  const { label, className, summary } = treasuryDisplay(account, amount, committed + draft, draft > 0);
  return <Tag className={className}>
    {label} {formatTaels(amount)}{summary && `（${summary}）`}
  </Tag>;
}

export type DeskTarget = { kind: 'matter' | 'echo'; id: string };

export type AskWang = (topic: AskTopic) => void;

export function AskButton(props: { onAskWang?: AskWang; label: string; excerpt: () => string }) {
  const { onAskWang, label, excerpt } = props;
  if (!onAskWang) return null;
  return <button type="button" className="ask-wang" onClick={event => {
    event.stopPropagation();
    event.currentTarget.closest<HTMLElement>('[popover]')?.hidePopover?.();
    onAskWang({ label, excerpt: excerpt() });
  }}>问问王承恩</button>;
}

export function canAskWang(desk: Desk, acting: boolean, settling: boolean) {
  return desk.filled && !acting && !settling;
}

// Everything the month lays before the emperor, in reading order (ADR 0167).
export function deskReplies(desk: Desk) {
  return [
    ...desk.echoes.map(({ decree_id, title, line, detail }, i) =>
      ({ id: `echo-${decree_id}-${i}`, label: title, text: line, detail })),
    ...desk.reports.map(({ item_id, handler, text }) =>
      ({ id: `report-${item_id}`, label: `密报 · ${handler}`, text })),
  ];
}

interface DeskModalProps extends DraftProps {
  eras: Era[];
  displayDate: Desk['date'];
  replies: ReturnType<typeof deskReplies>;
  onAskWang?: AskWang;
  target?: DeskTarget;
  treasury: NonNullable<Snapshot['game']>['treasury'];
  committed: Record<Treasury, number>;
  people: Entity[];
  deskClosed: boolean;
  acting: boolean;
  onOpenAudience: () => void;
  onMonth: () => void;
  desk: Desk;
  settling: boolean;
  settlingSince: number;
  running: boolean;
  count: number;
  choosePending: boolean;
  notice: ReactNode;
  onChoose: (matterId: string, petition: string, option: number, note?: string) => Promise<boolean>;
  onClose: () => void;
}

// 1 to 99: reign years and months.
function chineseNumber(value: number): string {
  const digits = ['', '一', '二', '三', '四', '五', '六', '七', '八', '九'];
  const tens = Math.floor(value / 10);
  return `${tens > 1 ? digits[tens] : ''}${tens ? '十' : ''}${digits[value % 10]}`;
}

export function formatMingDate(eras: Era[], year: number, month: number, day?: number): string {
  const era = eras.filter(({ first_year }) => first_year <= year).at(-1)!;
  const count = year - era.first_year + 1;
  const suffix = day === undefined ? '' : day === 20 ? '廿日' : `${day}日`;
  return `${era.name}${count === 1 ? '元' : chineseNumber(count)}年${month === 1 ? '正' : chineseNumber(month)}月${suffix}`;
}

type Answer = { paper: Petition; index: number };
export type Draft = {
  matterId: string;
  title: string;
  selected?: Answer;
  note: string;
  // Keep the same options mounted when streamed choices arrive before the last response.
  submitting?: Petition[];
  retry?: boolean;
  accepted?: Record<string, number>;
};
type DraftProps = { draft: Draft | null; setDraft: React.Dispatch<React.SetStateAction<Draft | null>> };

export type AcceptedByMatter = Map<string, Record<string, number>>;

export function withAccepted(matters: Matter[], draft: Draft | AcceptedByMatter | null): Matter[] {
  const byMatter = draft instanceof Map ? draft : draft?.accepted && new Map([[draft.matterId, draft.accepted]]);
  if (!byMatter?.size) return matters;
  return matters.map(matter => {
    const accepted = byMatter.get(matter.id);
    if (!accepted) return matter;
    const petitions = matter.petitions.map(p => p.choice === null && Object.hasOwn(accepted, p.id)
      ? { ...p, choice: accepted[p.id] } : p);
    return { ...matter, petitions, ruled: petitions.length >= matter.signers.length && petitions.every(p => p.choice !== null) };
  });
}

function currentDraft(draft: Draft | null, matters: Matter[]) {
  if (!draft) return null;
  const matter = matters.find(m => m.id === draft.matterId);
  if (draft.submitting) return draft;
  if (!matter || matter.ruled) return null;
  const selected = draft.selected;
  if (selected && !matter.petitions.some(p => p.id === selected.paper.id && p.choice === null)) return null;
  if (selected && isApproval(draft.title) && matter.petitions.some(p =>
    p.id !== selected.paper.id && p.choice !== null && isApproval(p.options[p.choice].title)
  )) return null;
  return draft;
}

function worldSections(entries: Desk['world']) {
  const groups: Record<NonNullable<Desk['world'][number]['priority']>, ReactNode[]> = { 头条: [], 大事: [], 琐事: [] };
  entries.forEach(({ line, priority = '大事' }, index) => {
    groups[priority].push(<Entry key={index} text={line} />);
  });
  const sections: ReactNode[] = [];
  if (groups.头条.length) sections.push(<div key="头条" className="world-headlines">
    <span className="decision-section-label">头条</span>{groups.头条}
  </div>);
  if (groups.大事.length) sections.push(<div key="大事">
    <span className="decision-section-label">大事</span>{groups.大事}
  </div>);
  if (groups.琐事.length) sections.push(<details key="琐事" className="world-briefs">
    <summary>琐事简报（{groups.琐事.length} 条）</summary>{groups.琐事}
  </details>);
  return sections;
}

export function DeskModal(props: DeskModalProps) {
  const { desk, target, treasury, committed, draft, setDraft, displayDate: { year, month } } = props;
  const ask = canAskWang(desk, props.acting, props.settling) ? props.onAskWang : undefined;
  const activeDraft = currentDraft(draft, desk.matters);
  useEffect(() => {
    if (!target) return;
    const node = document.querySelector(`[data-${target.kind}-id="${CSS.escape(target.id)}"]`);
    if (!node) return;
    node.scrollIntoView({ behavior: 'smooth', block: 'start' });
    node.classList.add('desk-highlight');
    return () => node.classList.remove('desk-highlight');
  }, [target]);
  const date = `${year} 年 ${month} 月 · ${formatMingDate(props.eras, year, month, 20)}`;
  const preview = draftSpend(activeDraft, desk.matters);
  const kicker = props.settling ? `${date} · 核账中` : date;
  // A delayed call is named after its section, then the paper or decree it is for.
  const late = (...slots: string[]) => desk.delayed.some(call => slots.some(slot => call === slot || call.startsWith(`${slot}:`)));
  const echoLate = late('work', 'echo', 'reports');
  const summary = desk.world.filter(entry => entry.line.startsWith('【御览提要】'));
  const worldEntries = desk.world.filter(entry => !entry.line.startsWith('【御览提要】'));
  const lines = (section: { line: string }[]) => section.map(({ line }, index) => <Entry key={index} text={line} />);
  return <section className="fullscreen-layer" role="dialog" aria-modal="true" aria-label="奏疏">
    <div className="fullscreen-scrim" onClick={props.onClose} />
    <div className="fullscreen-modal modal-bg-state">
      <header className="modal-header">
        <div className="modal-title">
          <div>
            <h1>奏疏</h1>
            <span>{props.settling && props.running && props.count === 0 ? '核账呈报中' : `${props.count} 案待览`} · {date}</span>
            {treasury && <span>
              {treasury.国库 != null && <Balance account="国库" amount={treasury.国库} committed={committed.国库} draft={preview.国库} />}
              {treasury.国库 != null && treasury.内库 != null && ' · '}
              {treasury.内库 != null && <Balance account="内库" amount={treasury.内库} committed={committed.内库} draft={preview.内库} />}
            </span>}
          </div>
        </div>
        <div className="modal-header-actions">
          <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
        </div>
      </header>
      <article key={date} className="state-document modal-scroll" aria-label="奏疏列表" aria-busy={props.settling}>
        {props.notice}
        {props.settling && props.running && <SettlingProgress key={props.settlingSince} desk={desk} date={date} settlingSince={props.settlingSince} />}
        {summary.length > 0 && <Paper kicker={kicker} title="御览提要" late={false}
          entries={summary.map(({ line }, i) => <Entry key={i} text={line.replace(/^【御览提要】/, '')} />)} />}
        <Paper kicker={kicker} title="京中见闻" ask={<AskButton onAskWang={ask} label="本月京中见闻" excerpt={() => desk.rumour ?? ''} />}
          late={late('rumour')} entries={desk.rumour ? [<Entry key="rumour" text={desk.rumour} />] : []} />
        <Paper kicker={kicker} title="旨意回音" late={echoLate} entries={props.replies.map(({ id, ...entry }) =>
          <Entry key={id} echoId={id} {...entry} onAskWang={ask} defaultOpen={false} />)} />
        <Paper kicker={kicker} title="候见" late={false} entries={lines(desk.waiting)} />
        <Paper kicker={kicker} title="天下事"
          ask={<AskButton onAskWang={ask} label="本月天下事" excerpt={() => worldEntries.map(e => e.line).join('\n')} />}
          late={late('world')} entries={worldSections(worldEntries)} />
        {desk.whisper?.trim() && <Paper kicker={kicker} title="御前低语 · 王承恩" late={false}
          entries={[<Entry key="whisper" text={desk.whisper} />]} />}
        {!props.settling && <BulkHold {...props} />}
        {desk.matters.map(matter => <Paper key={matter.id} matterId={matter.id} kicker={`${kicker} · 有司请旨`} title={matter.title}
          ask={<AskButton onAskWang={ask} label={matter.title} excerpt={() => matter.petitions.map(p =>
            [p.signer, p.text, p.options.map(o => o.title).join('、')].filter(Boolean).join('：')).join('\n')} />}
          late={!matter.petitions.length && late(...matter.signers.map(signer => `petition:${matter.id}:${signer}`))}
          entries={petitions(matter, props, { draft: activeDraft?.matterId === matter.id ? activeDraft : null, setDraft })} />)}
        <Paper kicker={kicker} title="有司请旨" late={late('matters')} entries={[]} />
        {props.deskClosed && !props.settling && <footer className="decision-document desk-complete">
          <strong>案头奏疏已批毕</strong>
          <button type="button" disabled={props.acting} onClick={props.onOpenAudience}>召对</button>
          <button type="button" disabled={props.acting} onClick={props.onMonth}>过月</button>
        </footer>}
      </article>
    </div>
  </section>;
}

function SettlingProgress({ desk, date, settlingSince }: { desk: Desk; date: string; settlingSince: number }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - settlingSince) / 1000));
  const rumour = Boolean(desk.rumour);
  const replyCount = desk.echoes.length + desk.reports.length;
  const petitionCount = desk.matters.reduce((sum, m) => sum + m.petitions.length, 0);
  const postSettle = rumour || replyCount > 0 || desk.matters.length > 0;
  const states = { done: '（已完成）', active: '（进行中）', pending: '（待开始）' };
  const stage = (state: keyof typeof states, label: string) => (
    <li className={`settling-stage ${state}`}>{label}<span className="sr-only">{states[state]}</span></li>
  );
  return <div className="decision-document settling-progress" role="status">
    <strong>{date} · 核账中</strong>
    <ol>
      {stage(postSettle ? 'done' : 'active',
        '1. 核账与回音' + (replyCount > 0 ? `（已呈 ${replyCount} 条）` : ''))}
      {stage(rumour ? 'done' : postSettle ? 'active' : 'pending', '2. 京中见闻')}
      {stage(postSettle ? 'active' : 'pending',
        '3. 呈递新疏' + (petitionCount > 0 ? `（已呈 ${petitionCount} 件）` : ''))}
    </ol>
    <p role="timer">已等待 {seconds < 60 ? seconds : `${Math.floor(seconds / 60)} 分 ${String(seconds % 60).padStart(2, '0')}`} 秒</p>
    <p>正在推演朝局与各地奏报，通常需数分钟，内容将陆续呈上，请勿刷新。</p>
    <p>核账期间可点右上角 ✕ 暂闭弹窗，查阅名册或史册。</p>
  </div>;
}

const hold = '留中';
const revise = '发回改票';

function answers(open: Petition[], title: string, selected?: Answer) {
  const result = selected && open.some(p => p.id === selected.paper.id) ? [selected] : [];
  const remainingTitle = selected ? hold : title;
  for (const paper of open) {
    if (paper.id === selected?.paper.id) continue;
    const index = paper.options.findIndex(option => option.title === remainingTitle);
    if (index >= 0) result.push({ paper, index });
  }
  return result;
}

function openPapers(papers: Petition[]) {
  return papers.filter(p => p.choice === null);
}

function draftSpend(draft: Draft | null, matters: Matter[]) {
  const open = openPapers(matters.find(m => m.id === draft?.matterId)?.petitions ?? []);
  const choices = draft ? answers(open, draft.title, draft.selected) : [];
  return totalSpend(choices.map(({ paper, index }) => paper.options[index]));
}

function matterHolds(matter: Matter) {
  if (matter.ruled || matter.petitions.length < matter.signers.length) return [];
  return answers(openPapers(matter.petitions), hold);
}

async function apply(matterId: string, choices: Answer[], onChoose: DeskModalProps['onChoose'], note?: string) {
  for (const [i, { paper, index }] of choices.entries()) {
    if (!await onChoose(matterId, paper.id, index, note)) return i;
  }
  return choices.length;
}

function BulkHold({ desk, choosePending, acting, onChoose, setDraft }: DeskModalProps) {
  const [stage, setStage] = useState<'idle' | 'confirm' | 'holding'>('idle');
  const inFlight = useRef(false);
  const disabled = choosePending || acting;
  const bulkHolding = stage === 'holding';
  const groups = desk.matters.map(m => ({ id: m.id, holds: matterHolds(m) })).filter(g => g.holds.length);
  if (groups.length < 2 && !bulkHolding) return null;
  async function holdAll() {
    if (disabled || inFlight.current) return;
    inFlight.current = true;
    setDraft(null);
    setStage('holding');
    try {
      for (const { id, holds } of groups) {
        if (await apply(id, holds, onChoose) < holds.length) break;
      }
    } finally {
      inFlight.current = false;
      setStage('idle');
    }
  }
  return <div className="decision-document bulk-hold">
    <strong>有司请旨</strong>
    {stage === 'confirm' ? <div className="decision-confirm">
      <button type="button" className="primary-action" disabled={disabled} onClick={holdAll}>
        确认留中余下 {groups.length} 案
      </button>
      <button type="button" className="secondary-action" onClick={() => setStage('idle')}>取消</button>
    </div> : <button type="button" className="secondary-action" disabled={disabled || bulkHolding} onClick={() => setStage('confirm')}>
      {bulkHolding ? '正在留中…' : '其余全留中'}
    </button>}
  </div>;
}

function isApproval(title: string) {
  return title !== hold && title !== revise;
}

function petitions({ id, petitions: papers, signers }: Matter, props: DeskModalProps, draftProps: DraftProps) {
  if (!papers.length) return [];
  const copies = papers.map(p => <PetitionCopy key={p.id} petition={p} people={props.people} />);
  const multi = Math.max(papers.length, signers.length) > 1;
  const pending = papers.length < signers.length;
  const { draft } = draftProps;
  const open = draft?.submitting ?? openPapers(papers);
  const decided = papers.filter(p => p.choice !== null && !draft?.submitting?.some(o => o.id === p.id));
  return [
    multi ? <div className="petition-comparison" key="copies">{copies}</div> : copies[0],
    <div className="decision-document-section" key="ruling">
      <span className="decision-section-label">{multi ? '圣断' : glossaryText('内阁票拟')}</span>
      {pending ? <p role="status">同案诸疏尚在呈递，待齐后一并圣断。</p> : <>
        {open.length === 0 && ruling(decided)}
        {open.length > 0 && decided.length > 0 && ruling(decided, true)}
        {open.length > 0 && <Options {...draftProps} matterId={id} open={open} multi={multi} props={props}
          siblingApproved={multi && decided.some(p => isApproval(p.options[p.choice!].title))} />}
      </>}
    </div>,
  ];
}

function source(p: Petition) {
  return p.signer ? `依${p.signer}疏：` : '';
}

function ruling(papers: Petition[], partial = false) {
  const choices = papers.map(p => ({ paper: p, title: p.options[p.choice!].title }));
  const approved = choices.filter(c => isApproval(c.title));
  if (papers.length === 1) return <MarkdownText glossary>{`已批：${choices[0].title}`}</MarkdownText>;
  if (!partial && choices.every(c => c.title === hold)) return <p>已批：全案留中</p>;
  if (!partial && choices.every(c => c.title === revise)) return <p>已批：发回改票</p>;
  const shown = !partial && approved.length === 1 && !choices.some(c => c.title === revise) ? approved : choices;
  return shown.map(({ paper, title }) =>
    <MarkdownText key={paper.id} glossary>{`已批：${source(paper)}${title}`}</MarkdownText>);
}

function optionTitle(title: string) {
  return title.replace(/^拟批：\s*/, '');
}

function Options({ matterId, open, multi, siblingApproved, props, draft, setDraft }: DraftProps & {
  matterId: string;
  open: Petition[];
  multi: boolean;
  siblingApproved: boolean;
  props: DeskModalProps;
}) {
  const inFlight = useRef(false);
  const disabled = props.choosePending || !!props.draft?.submitting;
  function groupLabel(title: string) {
    if (title !== hold) return title;
    return siblingApproved || draft?.retry ? '留中余疏' : '全案留中';
  }
  async function confirm() {
    if (!draft || disabled || inFlight.current) return;
    inFlight.current = true;
    const pending = { ...draft, submitting: open };
    setDraft(pending);
    let retry: Draft | null = draft;
    try {
      const choices = answers(open, draft.title, draft.selected);
      const applied = await apply(matterId, choices, props.onChoose,
        draft.title === revise ? draft.note.trim() : undefined);
      if (applied === choices.length) retry = null;
      else if (applied > 0) {
        // The selected paper is always first. Only automatic holds remain after it succeeds.
        const next = draft.selected ? { matterId, title: hold, note: '' } : draft;
        retry = { ...next, retry: true };
      }
    } finally {
      inFlight.current = false;
      setDraft(current => current === pending ? retry : current);
    }
  }
  function option(title: string, content: ReactNode, selected?: Answer) {
    const pressed = draft?.title === title && draft.selected?.paper.id === selected?.paper.id
      && draft.selected?.index === selected?.index;
    const retryHold = title === hold && multi && draft?.retry;
    return <Fragment key={selected ? `${selected.paper.id}-${selected.index}` : title}>
      <button type="button" className="decision-option" aria-pressed={pressed}
        disabled={disabled || (!selected && !open.some(p => p.options.some(o => o.title === title)))}
        onClick={() => { if (!pressed) setDraft({ ...draft, matterId, title, selected, note: '' }); }}>{content}</button>
      {pressed && <div className="decision-confirm">
        <span>拟批：{multi && selected && source(selected.paper)}
          {selected ? optionTitle(title) : groupLabel(title)}</span>
        {title === revise && <input type="text" className="revision-note" aria-label="改票谕旨"
          placeholder="可附一句改票谕旨（选填）" value={draft.note} disabled={disabled}
          onKeyDown={event => { if (event.key === 'Enter' && !event.nativeEvent.isComposing) event.preventDefault(); }}
          onChange={event => setDraft({ ...draft, note: event.target.value })} />}
        <button type="button" className="primary-action" disabled={disabled} onClick={confirm}>
          {draft.submitting ? '落批中…' : retryHold ? '重试留中余疏' : '落朱批'}
        </button>
        <button type="button" className="secondary-action" disabled={disabled} onClick={() => setDraft(null)}>取消</button>
      </div>}
    </Fragment>;
  }
  const emptyTreasury = props.treasury?.国库 != null && props.treasury.国库 <= 0;
  return <div className="decision-options">
    {emptyTreasury && !siblingApproved && open.some(p => p.options.some(o => (o.cost_wan?.国库 ?? 0) > 0)) &&
      <small className="treasury-warning">太仓现已归零；若批涉太仓支拨之项，落账恐成空票。</small>}
    {!siblingApproved && open.map(p => p.options.map(({ title, note }, index) => {
      if (multi && !isApproval(title)) return null;
      return option(title, <>
        <span className="decision-option-label"><MarkdownText glossary>{(multi ? source(p) : '拟批：') + optionTitle(title)}</MarkdownText></span>
        <span className="decision-option-hint"><MarkdownText glossary>{note}</MarkdownText></span>
      </>, { paper: p, index });
    }))}
    {multi && [hold, revise].map(title => option(title, groupLabel(title)))}
  </div>;
}

function Paper(props: { ask?: ReactNode; kicker: string; title: string; late: boolean; entries: ReactNode[]; matterId?: string }) {
  if (!props.matterId && !props.entries.length && !props.late) return null;
  return <article className="decision-document" data-matter-id={props.matterId}>
    <div className="decision-head">
      <span className="decision-kicker">{props.kicker}</span>
      <h2 className="decision-title">{props.title}</h2>
    </div>
    <section>
      {props.entries}
      {props.entries.length > 0 && props.ask}
      {props.late && <div className="decision-document-section" role="status"><p>此件尚在路上，到了便呈。</p></div>}
    </section>
  </article>;
}

function Entry(props: { onAskWang?: AskWang; echoId?: string; label?: string; text: string; detail?: string; defaultOpen?: boolean }) {
  const [expanded, setExpanded] = useState(props.defaultOpen ?? true);
  return <div className="decision-document-section" data-echo-id={props.echoId}>
    {props.label && <span className="decision-section-label">{props.label}</span>}
    <MarkdownText glossary>{props.text}</MarkdownText>
    {props.detail && <details open={expanded} onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>详情</summary>
      <MarkdownText glossary>{props.detail}</MarkdownText>
    </details>}
    {props.label && <AskButton onAskWang={props.onAskWang} label={props.label}
      excerpt={() => props.detail === undefined ? props.text : props.text + '\n' + props.detail} />}
  </div>;
}

function PetitionCopy({ petition, people }: { petition: Petition; people: Entity[] }) {
  const person = people.find(person => person.key === petition.signer);
  const office = person ? officeLine(person) : '';
  return <div className="decision-document-section">
    <span className="decision-section-label">疏文</span>
    {(petition.signer || petition.revision_of) && <div className="petition-signer-line">
      {petition.signer && <span className="petition-signer-name">{petition.signer}</span>}
      {office && <span className="petition-signer-office">{glossaryText(office)}</span>}
      {petition.revision_of && <small>改票</small>}
    </div>}
    <MarkdownText glossary>{petition.text}</MarkdownText>
  </div>;
}
