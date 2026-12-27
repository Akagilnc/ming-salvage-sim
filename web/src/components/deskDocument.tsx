import type { ReactNode } from 'react';
import type { Desk, Matter, Petition } from '../types';
import { MarkdownText } from './markdownText';

// Everything the month lays before the emperor, in reading order (ADR 0167).
export function DeskModal(props: {
  desk: Desk;
  settling: boolean;
  count: number;
  choosing: Set<string>;
  notice: ReactNode;
  onChoose: (petition: string, option: number) => void;
  onClose: () => void;
}) {
  const desk = props.desk;
  const date = `${desk.date.year} 年 ${desk.date.month} 月`;
  const kicker = props.settling ? `${date} · 核账中` : date;
  // A delayed call is named after its section, then the paper or decree it is for.
  const late = (...slots: string[]) => desk.delayed.some(call => slots.some(slot => call === slot || call.startsWith(`${slot}:`)));
  const lines = (section: { line: string }[]) => section.map(({ line }, index) => <Entry key={index} text={line} />);
  return <section className="fullscreen-layer" role="dialog" aria-modal="true" aria-label="奏疏">
    <div className="fullscreen-scrim" onClick={props.onClose} />
    <div className="fullscreen-modal modal-bg-state">
      <header className="modal-header">
        <div className="modal-title">
          <div>
            <h1>奏疏</h1>
            <span>{props.count} 件待览 · {date}</span>
          </div>
        </div>
        <div className="modal-header-actions">
          <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
        </div>
      </header>
      <article className="state-document modal-scroll" aria-label="奏疏列表" aria-busy={props.settling}>
        {props.notice}
        <Paper kicker={kicker} title="京中见闻" late={late('rumour')} entries={desk.rumour ? [<Entry key="rumour" text={desk.rumour} />] : []} />
        <Paper kicker={kicker} title="旨意回音" late={late('front_plan', 'work', 'echo', 'reports')} entries={[
          ...desk.echoes.map(echo => <Entry key={echo.decree_id} label={echo.title} text={echo.line} detail={echo.detail} />),
          ...desk.reports.map(report => <Entry key={report.item_id} label={`密报 · ${report.handler}`} text={report.text} />),
        ]} />
        {desk.matters.map(matter => <Paper key={matter.id} titled kicker={`${kicker} · 有司请旨`} title={matter.title}
          late={late(...matter.signers.map(signer => `petition:${matter.id}:${signer}`))} entries={petitions(matter, props)} />)}
        <Paper kicker={kicker} title="有司请旨" late={late('matters')} entries={[]} />
        <Paper kicker={kicker} title="天下事" late={late('world')} entries={lines(desk.world)} />
        <Paper kicker={kicker} title="候见" late={false} entries={lines(desk.waiting)} />
      </article>
    </div>
  </section>;
}

function petitions(matter: Matter, props: { choosing: Set<string>; onChoose: (petition: string, option: number) => void }) {
  return matter.petitions.flatMap(petition => [
    <PetitionCopy key={petition.id} petition={petition} />,
    <OptionList key={`${petition.id}-options`} petition={petition} choosing={props.choosing.has(petition.id)} onChoose={option => props.onChoose(petition.id, option)} />,
  ]);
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

function Entry(props: { label?: string; text: string; detail?: string }) {
  return <div className="decision-document-section">
    {props.label && <span className="decision-section-label">{props.label}</span>}
    <MarkdownText>{props.text}</MarkdownText>
    {props.detail && <details><summary>详情</summary><MarkdownText>{props.detail}</MarkdownText></details>}
  </div>;
}

function PetitionCopy(props: { petition: Petition }) {
  const petition = props.petition;
  return <div className="decision-document-section">
    <span className="decision-section-label">疏文</span>
    {petition.signer ? <MarkdownText>{petition.signer}</MarkdownText> : null}
    {petition.revision_of ? <small>改票</small> : null}
    <MarkdownText>{petition.text}</MarkdownText>
  </div>;
}

function OptionList(props: { petition: Petition; choosing: boolean; onChoose: (option: number) => void }) {
  const { options, choice } = props.petition;
  return <div className="decision-document-section">
    <span className="decision-section-label">内阁票拟</span>
    {choice !== null ? <MarkdownText>{`已批：${options[choice].title}`}</MarkdownText> : <div className="decision-options">
      {options.map((option, index) => <button type="button" className="decision-option" disabled={props.choosing} key={index} onClick={() => props.onChoose(index)}>
        <span className="decision-option-label"><MarkdownText>{`拟批：${option.title}`}</MarkdownText></span>
        <span className="decision-option-hint"><MarkdownText>{option.note}</MarkdownText></span>
      </button>)}
    </div>}
  </div>;
}
