import { useEffect, useState, type ReactNode } from 'react';
import type { Desk, Entity, Matter, Petition, Snapshot } from '../types';
import { glossaryText } from './glossaryText';
import { officeLine } from './recordDrawer';
import { MarkdownText } from './markdownText';

export function formatTaels(amount: number): string {
  if (Math.round(amount) === 0 || Math.abs(amount) >= 10000) return `${(amount / 10000).toFixed(1)} 万两`;
  return `${Math.round(amount)} 两`;
}

export type DeskTarget = { kind: 'matter' | 'echo'; id: string };

// Everything the month lays before the emperor, in reading order (ADR 0167).
interface DeskModalProps {
  target?: DeskTarget;
  treasury: NonNullable<Snapshot['game']>['treasury'];
  people: Entity[];
  deskClosed: boolean;
  acting: boolean;
  onOpenAudience: () => void;
  onMonth: () => void;
  desk: Desk;
  settling: boolean;
  running: boolean;
  count: number;
  choosing: Set<string>;
  choosePending: boolean;
  notice: ReactNode;
  onChoose: (petition: string, option: number) => Promise<boolean>;
  onClose: () => void;
}

export function formatMingDate(year: number, month: number, day?: number): string {
  const era = year === 1627 ? '天启七年' : year === 1628 ? '崇祯元年'
    : year > 1628 ? `崇祯${year - 1627}年` : `${year} 年`;
  const months = ['', '正', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一', '十二'];
  const suffix = day === undefined ? '' : day === 20 ? '廿日' : `${day}日`;
  return `${era}${months[month]}月${suffix}`;
}

export function DeskModal(props: DeskModalProps) {
  const { desk, target, treasury } = props;
  useEffect(() => {
    if (!target) return;
    const node = document.querySelector(`[data-${target.kind}-id="${CSS.escape(target.id)}"]`);
    if (!node) return;
    node.scrollIntoView({ behavior: 'smooth', block: 'start' });
    node.classList.add('desk-highlight');
    return () => node.classList.remove('desk-highlight');
  }, [target]);
  const date = `${desk.date.year} 年 ${desk.date.month} 月 · ${formatMingDate(desk.date.year, desk.date.month, 20)}`;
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
            <span>{props.settling && props.running && props.count === 0 ? '核账呈报中' : `${props.count} 件待览`} · {date}</span>
            {treasury && <span>
              {treasury.国库 != null && <b className={treasury.国库 <= 0 ? 'treasury-warning' : undefined}>太仓 {formatTaels(treasury.国库)}</b>}
              {treasury.国库 != null && treasury.内库 != null && ' · '}
              {treasury.内库 != null && `内库 ${formatTaels(treasury.内库)}`}
            </span>}
          </div>
        </div>
        <div className="modal-header-actions">
          <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
        </div>
      </header>
      <article key={date} className="state-document modal-scroll" aria-label="奏疏列表" aria-busy={props.settling}>
        {props.notice}
        {props.settling && props.running && <SettlingProgress desk={desk} echoLate={echoLate} />}
        {summary.length > 0 && <Paper kicker={kicker} title="御览提要" late={false}
          entries={summary.map(({ line }, i) => <Entry key={i} text={line.replace(/^【御览提要】/, '')} />)} />}
        <Paper kicker={kicker} title="京中见闻" late={late('rumour')} entries={desk.rumour ? [<Entry key="rumour" text={desk.rumour} />] : []} />
        <Paper kicker={kicker} title="旨意回音" late={echoLate} entries={[
          ...desk.echoes.map((echo, index) => <Entry key={echo.decree_id} echoId={echo.decree_id} label={echo.title} text={echo.line}
            detail={echo.detail} defaultOpen={index < 3} />),
          ...desk.reports.map(report => <Entry key={report.item_id} label={`密报 · ${report.handler}`} text={report.text} />),
        ]} />
        <Paper kicker={kicker} title="候见" late={false} entries={lines(desk.waiting)} />
        {desk.matters.map(matter => <Paper key={matter.id} matterId={matter.id} kicker={`${kicker} · 有司请旨`} title={matter.title}
          late={late(...matter.signers.map(signer => `petition:${matter.id}:${signer}`))} entries={petitions(matter, props)} />)}
        <Paper kicker={kicker} title="有司请旨" late={late('matters')} entries={[]} />
        <Paper kicker={kicker} title="天下事" late={late('world')} entries={lines(worldEntries)} />
        {props.deskClosed && !props.settling && <footer className="decision-document desk-complete">
          <strong>案头奏疏已批毕</strong>
          <button type="button" disabled={props.acting} onClick={props.onOpenAudience}>召对</button>
          <button type="button" disabled={props.acting} onClick={props.onMonth}>过月</button>
        </footer>}
      </article>
    </div>
  </section>;
}

function SettlingProgress({ desk, echoLate }: { desk: Desk; echoLate: boolean }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const start = performance.now();
    const timer = window.setInterval(() => setSeconds(Math.floor((performance.now() - start) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const rumour = Boolean(desk.rumour);
  const replyCount = desk.echoes.length + desk.reports.length;
  const petitionCount = desk.matters.reduce((sum, m) => sum + m.petitions.length, 0);
  const states = { done: '（已完成）', active: '（进行中）', pending: '（待开始）' };
  const stage = (state: keyof typeof states, label: string) => (
    <li className={`settling-stage ${state}`}>{label}<span className="sr-only">{states[state]}</span></li>
  );
  return <div className="decision-document settling-progress" role="status">
    <ol>
      {stage(rumour ? 'done' : 'active', '1. 京中见闻')}
      {stage(rumour || echoLate || replyCount > 0 ? 'active' : 'pending',
        '2. 旨意回音' + (replyCount > 0 ? `（已呈 ${replyCount} 条）` : ''))}
      {stage(petitionCount > 0 ? 'active' : 'pending',
        '3. 呈递新疏' + (petitionCount > 0 ? `（已呈 ${petitionCount} 件）` : ''))}
    </ol>
    <p role="timer">已等待 {seconds < 60 ? seconds : `${Math.floor(seconds / 60)} 分 ${String(seconds % 60).padStart(2, '0')}`} 秒</p>
    <p>正在推演本月朝局与各地奏报，通常需数分钟，内容将陆续呈上，请勿刷新。</p>
  </div>;
}

function petitions(matter: Matter, props: DeskModalProps) {
  const papers = matter.petitions;
  const approved = papers.some(p => p.choice !== null && !['发回改票', '留中'].includes(p.options[p.choice].title));
  const holds = approved ? papers.flatMap(p => {
    if (p.choice !== null) return [];
    const option = p.options.findIndex(o => o.title === '留中');
    return option < 0 ? [] : [{ id: p.id, option }];
  }) : [];
  const entries = papers.flatMap(petition => [
    <PetitionCopy key={petition.id} petition={petition} people={props.people} />,
    <OptionList key={`${petition.id}-options`} petition={petition} siblingApproved={approved}
      choosing={props.choosePending || props.choosing.has(petition.id)} onChoose={option => props.onChoose(petition.id, option)} />,
  ]);
  if (papers.length > 1) entries.unshift(<div key="hint" className="matter-hint">
    本案共 {papers.length} 疏并行，择一而准，余疏可留中。
    {holds.length > 0 && <button type="button" disabled={props.choosePending || holds.some(({ id }) => props.choosing.has(id))}
      onClick={async () => {
        for (const { id, option } of holds) {
          if (!await props.onChoose(id, option)) break;
        }
      }}>余疏一键留中</button>}
  </div>);
  return entries;
}

function Paper(props: { kicker: string; title: string; late: boolean; entries: ReactNode[]; matterId?: string }) {
  if (!props.matterId && !props.entries.length && !props.late) return null;
  return <article className="decision-document" data-matter-id={props.matterId}>
    <div className="decision-head">
      <span className="decision-kicker">{props.kicker}</span>
      <h2 className="decision-title">{props.title}</h2>
    </div>
    <section>
      {props.entries}
      {props.late && <div className="decision-document-section" role="status"><p>此件尚在路上，到了便呈。</p></div>}
    </section>
  </article>;
}

function Entry(props: { echoId?: string; label?: string; text: string; detail?: string; defaultOpen?: boolean }) {
  const [expanded, setExpanded] = useState(props.defaultOpen ?? true);
  return <div className="decision-document-section" data-echo-id={props.echoId}>
    {props.label && <span className="decision-section-label">{props.label}</span>}
    <MarkdownText glossary>{props.text}</MarkdownText>
    {props.detail && <details open={expanded} onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>详情</summary>
      <MarkdownText glossary>{props.detail}</MarkdownText>
    </details>}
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

function OptionList(props: { petition: Petition; siblingApproved: boolean; choosing: boolean; onChoose: (option: number) => void }) {
  const { options, choice } = props.petition;
  return <div className="decision-document-section">
    <span className="decision-section-label">{glossaryText('内阁票拟')}</span>
    {props.siblingApproved && choice === null && <p className="petition-sibling-hint" role="note">本案已准他疏；再批将并行叠加（可能重复拨银），无意并行请留中或发回改票。</p>}
    {choice !== null ? <MarkdownText glossary>{`已批：${options[choice].title}`}</MarkdownText> : <div className="decision-options">
      {options.map((option, index) => <button type="button" className="decision-option" disabled={props.choosing} key={index} onClick={() => props.onChoose(index)}>
        <span className="decision-option-label"><MarkdownText glossary>{`拟批：${option.title}`}</MarkdownText></span>
        <span className="decision-option-hint"><MarkdownText glossary>{option.note}</MarkdownText></span>
      </button>)}
    </div>}
  </div>;
}
