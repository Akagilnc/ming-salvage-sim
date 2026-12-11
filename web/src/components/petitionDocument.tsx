import { useId } from 'react';
import type { Petition } from '../types';
import { MarkdownText } from './markdownText';

export function petitionKicker(year: number, month: number, settling: boolean): string {
  return [`${year} 年 ${month} 月`, settling ? '核账中' : '', '有司请旨'].filter(Boolean).join(' · ');
}

function PetitionCopy(props: { petition: Petition; returned: boolean }) {
  const petition = props.petition;
  return <>
    {petition.signer ? <MarkdownText>{petition.signer}</MarkdownText> : null}
    {!props.returned && petition.target ? <MarkdownText>{`被劾人：${petition.target}`}</MarkdownText> : null}
    {!props.returned && petition.revision_of ? <small>改票</small> : null}
    <MarkdownText>{petition.text}</MarkdownText>
  </>;
}

function OptionList(props: { petition: Petition; choosing: boolean; onChoose: (option: number) => void }) {
  const id = useId();
  return <div className="decision-document-section">
    <span className="decision-section-label">内阁票拟</span>
    <div className="decision-options">
      {props.petition.options.map((option, index) => <div className="decision-option" key={index}>
        {/* The native button spans the box; links in the text sit outside it, above it, for reading. */}
        <button type="button" className="decision-option-choose" disabled={props.choosing}
          aria-labelledby={`${id}-${index}-label ${id}-${index}-hint`} onClick={() => props.onChoose(index)} />
        <span className="decision-option-label" id={`${id}-${index}-label`}><MarkdownText>{`拟批：${option.title}`}</MarkdownText></span>
        <span className="decision-option-hint" id={`${id}-${index}-hint`}><MarkdownText>{option.note}</MarkdownText></span>
      </div>)}
    </div>
  </div>;
}

export function PetitionDocument(props: {
  kicker: string;
  title: string;
  petition: Petition;
  returned?: boolean;
  status?: string;
  choosing?: boolean;
  onChoose?: (option: number) => void;
}) {
  return <article className="decision-document">
    <div className="decision-head">
      <span className="decision-kicker">{props.kicker}</span>
      <h2 className="decision-title">{props.title}</h2>
    </div>
    <section>
      <div className="decision-document-section">
        <span className="decision-section-label">疏文</span>
        <PetitionCopy petition={props.petition} returned={Boolean(props.returned)} />
        {props.status ? <p>{props.status}</p> : null}
      </div>
      {props.onChoose ? <OptionList petition={props.petition} choosing={Boolean(props.choosing)} onChoose={props.onChoose} /> : null}
    </section>
  </article>;
}

export function PetitionChoiceList(props: {
  kicker: string;
  petitions: Petition[];
  choosing: Set<string>;
  onChoose: (petition: string, option: number) => void;
}) {
  return <>
    {props.petitions.map(petition => <PetitionDocument
      key={petition.id} kicker={props.kicker} title="奏疏批红" petition={petition}
      choosing={props.choosing.has(petition.id)} onChoose={option => props.onChoose(petition.id, option)} />)}
  </>;
}
