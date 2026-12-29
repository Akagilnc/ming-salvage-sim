import { useState, type ReactNode } from 'react';
import type { Desk, Entity, Matter, Petition } from '../types';
import { glossaryText } from './glossaryText';
import { officeLine } from './recordDrawer';
import { MarkdownText } from './markdownText';

// Everything the month lays before the emperor, in reading order (ADR 0167).
interface DeskModalProps {
  people: Entity[];
  waitingPeople: string[];
  deskClosed: boolean;
  acting: boolean;
  onOpenAudience: () => void;
  onMonth: () => void;
  desk: Desk;
  settling: boolean;
  running: boolean;
  count: number;
  choosing: Set<string>;
  notice: ReactNode;
  onChoose: (petition: string, option: number) => void;
  onClose: () => void;
}

export function formatMingDate(year: number, month: number): string {
  const era = year === 1627 ? '天启七年' : year === 1628 ? '崇祯元年'
    : year > 1628 ? `崇祯${year - 1627}年` : `${year} 年`;
  const months = ['', '正', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一', '十二'];
  return `${era}${months[month]}月`;
}

export function DeskModal(props: DeskModalProps) {
  const desk = props.desk;
  const date = `${desk.date.year} 年 ${desk.date.month} 月 · ${formatMingDate(desk.date.year, desk.date.month)}`;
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
          ...desk.echoes.map((echo, index) => <Entry key={echo.decree_id} label={echo.title} text={echo.line}
            detail={echo.detail} defaultOpen={index < 3} />),
          ...desk.reports.map(report => <Entry key={report.item_id} label={`密报 · ${report.handler}`} text={report.text} />),
        ]} />
        <Paper kicker={kicker} title="候见" late={false} entries={props.waitingPeople.length === 0 && !props.settling
          ? [<Entry key="empty" text="今夜殿外无臣僚候见。" />] : lines(desk.waiting)} />
        {desk.matters.map(matter => <Paper key={matter.id} titled kicker={`${kicker} · 有司请旨`} title={matter.title}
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
    <p>正在推演本月朝局与各地奏报，通常需数分钟，内容将陆续呈上，请勿刷新。</p>
  </div>;
}

function petitions(matter: Matter, props: DeskModalProps) {
  return matter.petitions.flatMap(petition => {
    const siblingApproved = matter.petitions.some(other => other.id !== petition.id
      && other.choice !== null && other.options[other.choice]?.title !== '发回改票');
    return [
      <PetitionCopy key={petition.id} petition={petition} people={props.people} />,
      <OptionList key={`${petition.id}-options`} petition={petition} siblingApproved={siblingApproved}
        choosing={props.choosing.has(petition.id)} onChoose={option => props.onChoose(petition.id, option)} />,
    ];
  });
}

function Paper(props: { kicker: string; title: string; late: boolean; entries: ReactNode[]; titled?: boolean }) {
  if (!props.titled && !props.entries.length && !props.late) return null;
  return <article className="decision-document">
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

function Entry(props: { label?: string; text: string; detail?: string; defaultOpen?: boolean }) {
  const [expanded, setExpanded] = useState(props.defaultOpen ?? true);
  return <div className="decision-document-section">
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
    {props.siblingApproved && choice === null && <p className="petition-sibling-hint" role="note">本案已准他疏；再批将并行叠加（可能重复拨银），无意并行请发回改票。</p>}
    {choice !== null ? <MarkdownText glossary>{`已批：${options[choice].title}`}</MarkdownText> : <div className="decision-options">
      {options.map((option, index) => <button type="button" className="decision-option" disabled={props.choosing} key={index} onClick={() => props.onChoose(index)}>
        <span className="decision-option-label"><MarkdownText glossary>{`拟批：${option.title}`}</MarkdownText></span>
        <span className="decision-option-hint"><MarkdownText glossary>{option.note}</MarkdownText></span>
      </button>)}
    </div>}
  </div>;
}
