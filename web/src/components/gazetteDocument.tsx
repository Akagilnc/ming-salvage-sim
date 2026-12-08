import type { ReactNode } from 'react';
import { MarkdownText } from './markdownText';

export function gazetteMasthead(year: number, month: number): string {
  return `邸报 · ${year} 年 ${month} 月 · 通政使司发抄`;
}

export function gazetteRecordMasthead(record: Record<string, unknown> | undefined): string {
  const date = record?.date;
  if (typeof date !== 'object' || date === null) return '邸报 · 通政使司发抄';
  const fields = date as { year?: unknown; month?: unknown };
  if (typeof fields.year !== 'number' || typeof fields.month !== 'number') return '邸报 · 通政使司发抄';
  return gazetteMasthead(fields.year, fields.month);
}

function GazetteDocument(props: { masthead: string; text: string; streaming?: boolean }) {
  return <article className="gazette-document modal-scroll">
    <div className="gazette-masthead">
      <b>邸报</b>
      <span>{props.masthead}</span>
    </div>
    <div className="memorial-text"><MarkdownText streaming={props.streaming}>{props.text}</MarkdownText></div>
  </article>;
}

export function GazetteShell(props: {
  masthead: string;
  text: string;
  onDismiss: () => void;
  streaming?: boolean;
  dismissDisabled?: boolean;
  alert?: ReactNode;
  settlement?: boolean;
}) {
  return <div className={props.settlement ? 'gazette-shell settlement-gazette-shell' : 'gazette-shell'}>
    {props.alert}
    <GazetteDocument masthead={props.masthead} text={props.text} streaming={props.streaming} />
    <div className="gazette-dismiss">
      <button type="button" className="gazette-dismiss-btn" disabled={props.dismissDisabled} onClick={props.onDismiss}>朕已知悉</button>
    </div>
  </div>;
}

export type SettlementGazette = {
  text: string;
  streaming: boolean;
  masthead: string;
  dismissDisabled: boolean;
  onDismiss: () => void;
  alert: ReactNode;
};

export function SettlementGazettePanel(props: SettlementGazette) {
  return <div className="settlement-gazette-panel" role="region" aria-label="本月邸报" aria-busy={props.dismissDisabled}>
    <GazetteShell settlement alert={props.alert} masthead={props.masthead} text={props.text}
      streaming={props.streaming} dismissDisabled={props.dismissDisabled} onDismiss={props.onDismiss} />
  </div>;
}
