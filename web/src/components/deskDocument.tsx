import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react';
import type { AskTopic, Desk, Entity, Era, Matter, Petition, PetitionOption, Snapshot } from '../types';
import { glossaryText } from './glossaryText';
import { officeLine } from './recordDrawer';
import { MarkdownText } from './markdownText';

export function formatTaels(amount: number): string {
  if (Math.round(amount) === 0 || Math.abs(amount) >= 10000) return `${(amount / 10000).toFixed(1)} 万两`;
  return `${Math.round(amount)} 两`;
}

export function totalSpend(options: PetitionOption[]) {
  const total: Record<string, number> = {};
  for (const { cost_wan } of options) {
    for (const [account, wan] of Object.entries(cost_wan ?? {})) total[account] = (total[account] ?? 0) + wan * 10000;
  }
  return total;
}

export const treasuryName = (account: string) => account === '国库' ? '太仓旧饷' : account;

export function treasuryDisplay(account: string, balance: number, committed = 0, preview = false) {
  const warning = (account === '国库' && balance <= 0) || (committed > 0 && committed > balance);
  const wan = (taels: number) => Number((taels / 10000).toFixed(1));
  return {
    label: treasuryName(account),
    className: warning ? 'treasury-warning' : undefined,
    summary: committed > 0 ? `${preview ? '含拟选' : '已批出'} ${wan(committed)} 万 · 余约 ${wan(balance - committed)} 万` : '',
  };
}

export const ledgerId = (account: string) => `ledger-${account}`;

function Balance({ account, amount, committed = 0, draft = 0 }: { account: string; amount: number; committed?: number; draft?: number }) {
  const { label, className, summary } = treasuryDisplay(account, amount, committed + draft, draft > 0);
  return <button type="button" popoverTarget={ledgerId(account)} className={className} title={label + '月结'}>
    {label} {formatTaels(amount)}{summary && `（${summary}）`}
  </button>;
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

export type Drafts = Record<string, { index: number; note: string }>;

interface DeskModalProps {
  drafts: Drafts;
  setDrafts: React.Dispatch<React.SetStateAction<Drafts>>;
  eras: Era[];
  replies: ReturnType<typeof deskReplies>;
  onAskWang?: AskWang;
  target?: DeskTarget;
  treasury: NonNullable<Snapshot['game']>['treasury'];
  committed: Record<string, number>;
  people: Entity[];
  acting: boolean;
  onOpenAudience: () => void;
  onMonth: () => void;
  desk: Desk;
  settling: boolean;
  settlingSince: number;
  running: boolean;
  pendingPapers: Petition[];
  choosePending: boolean;
  notice: ReactNode;
  onChoose: (petition: string, option: number, note?: string) => Promise<boolean>;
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
  const { desk, target, treasury, committed, drafts, pendingPapers } = props;
  const { year, month } = desk.date;
  const ask = canAskWang(desk, props.acting, props.settling) ? props.onAskWang : undefined;

  useEffect(() => {
    if (!target) return;
    const node = document.querySelector(`[data-${target.kind}-id="${CSS.escape(target.id)}"]`);
    if (!node) return;
    node.scrollIntoView({ behavior: 'smooth', block: 'start' });
    node.classList.add('desk-highlight');
    return () => node.classList.remove('desk-highlight');
  }, [target]);
  const date = `${year} 年 ${month} 月 · ${formatMingDate(props.eras, year, month, 20)}`;
  const preview = totalSpend(pendingPapers.flatMap(p => drafts[p.id] ? [p.options[drafts[p.id].index]] : []));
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
            <span>{props.settling && props.running && pendingPapers.length === 0 ? '核账呈报中' : `${pendingPapers.length} 件待批`} · {date}</span>
            {treasury && <span>{Object.entries(treasury).map(([account, amount], index) => <Fragment key={account}>
              {index > 0 && ' · '}<Balance account={account} amount={amount} committed={committed[account]} draft={preview[account]} />
            </Fragment>)}</span>}
          </div>
        </div>
        <div className="modal-header-actions">
          <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
        </div>
      </header>
      <article key={date} className="state-document modal-scroll" aria-label="奏疏列表" aria-busy={props.settling}>
        {props.notice}
        {props.settling && props.running && <SettlingProgress key={props.settlingSince} desk={desk} petitionCount={pendingPapers.length} date={date} settlingSince={props.settlingSince} />}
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
          late={late(...matter.signers.map(signer => `petition:${matter.id}:${signer}`))}
          entries={petitions(matter, props)} />)}
        <Paper kicker={kicker} title="有司请旨" late={late('matters')} entries={[]} />
      </article>
      {!props.settling && <footer className="decision-document desk-complete">
        {pendingPapers.length === 0 && <strong>案头奏疏已批毕</strong>}
        <button type="button" disabled={props.acting || props.choosePending} onClick={props.onOpenAudience}>召对</button>
        <button type="button" disabled={props.acting || props.choosePending} onClick={props.onMonth}>过月</button>
      </footer>}
    </div>
  </section>;
}

function SettlingProgress({ desk, date, settlingSince, petitionCount }: { desk: Desk; petitionCount: number; date: string; settlingSince: number }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - settlingSince) / 1000));
  const rumour = Boolean(desk.rumour);
  const replyCount = desk.echoes.length + desk.reports.length;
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

function BulkHold({ pendingPapers: papers, choosePending, acting, onChoose }: DeskModalProps) {
  const [stage, setStage] = useState<'idle' | 'confirm' | 'holding'>('idle');
  const inFlight = useRef(false);
  const disabled = choosePending || acting;
  const bulkHolding = stage === 'holding';
  if (papers.length < 2 && !bulkHolding) return null;
  async function holdAll() {
    if (disabled || inFlight.current) return;
    inFlight.current = true;
    setStage('holding');
    try {
      for (const paper of papers) {
        if (!await onChoose(paper.id, paper.dispositions.indexOf('held'))) break;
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
        确认留中余下 {papers.length} 件
      </button>
      <button type="button" className="secondary-action" onClick={() => setStage('idle')}>取消</button>
    </div> : <button type="button" className="secondary-action" disabled={disabled || bulkHolding} onClick={() => setStage('confirm')}>
      {bulkHolding ? '正在留中…' : '其余全留中'}
    </button>}
  </div>;
}

function petitions({ petitions: papers, signers }: Matter, props: DeskModalProps) {
  if (!papers.length) return [];
  const copies = papers.map(p => <PetitionCopy key={p.id} petition={p} people={props.people} />);
  const multi = signers.length > 1;
  return [
    multi ? <div className="petition-comparison" key="copies">{copies}</div> : copies[0],
    <div className="decision-document-section" key="ruling">
      <span className="decision-section-label">{multi ? '圣断' : glossaryText('内阁票拟')}</span>
      {papers.map(p => {
        const source = multi && p.signer ? `依${p.signer}疏：` : '';
        return p.choice === null
          ? <Options key={p.id} paper={p} source={source} props={props} />
          : <MarkdownText key={p.id} glossary>{`已批：${source}${p.options[p.choice].title}`}</MarkdownText>;
      })}
    </div>,
  ];
}

function Options({ paper, source, props }: { paper: Petition; source: string; props: DeskModalProps }) {
  const { drafts, setDrafts, choosePending, treasury, onChoose } = props;
  const draft = drafts[paper.id];
  function select(index: number, note = '') {
    setDrafts(current => ({ ...current, [paper.id]: { index, note } }));
  }
  function cancel() {
    setDrafts(current => {
      const next = { ...current };
      delete next[paper.id];
      return next;
    });
  }
  return <div className="decision-options">
    {Object.entries(treasury ?? {}).map(([account, amount]) => amount <= 0 && paper.options.some(o => (o.cost_wan?.[account] ?? 0) > 0) &&
      <small key={account} className="treasury-warning">{treasuryName(account)}现已归零；若批涉{treasuryName(account)}支拨之项，落账恐成空票。</small>)}
    {paper.options.map(({ title, note }, index) => {
      const pressed = draft?.index === index;
      const returned = paper.dispositions[index] === 'returned';
      const label = source + title.replace(/^拟批：\s*/, '');
      return <Fragment key={index}>
        <button type="button" className="decision-option" aria-pressed={pressed}
          disabled={choosePending} onClick={() => { if (!pressed) select(index); }}>
          <span className="decision-option-label"><MarkdownText glossary>{(source ? '' : '拟批：') + label}</MarkdownText></span>
          <span className="decision-option-hint"><MarkdownText glossary>{note}</MarkdownText></span>
        </button>
        {pressed && <div className="decision-confirm">
          <span>拟批：{label}</span>
          {returned && <input type="text" className="revision-note" aria-label="改票谕旨"
            placeholder="可附一句改票谕旨（选填）" value={draft.note} disabled={choosePending}
            onChange={event => select(index, event.target.value)} />}
          <button type="button" className="primary-action" disabled={choosePending}
            onClick={() => onChoose(paper.id, index, returned ? draft.note.trim() : undefined)}>落朱批</button>
          <button type="button" className="secondary-action" disabled={choosePending} onClick={cancel}>取消</button>
        </div>}
      </Fragment>;
    })}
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
