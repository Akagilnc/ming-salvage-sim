import { MarkdownText } from './markdownText';

function gazetteMasthead(record: Record<string, unknown> | undefined): string {
  const date = record?.date;
  if (typeof date !== 'object' || date === null) return '邸报 · 通政使司发抄';
  const fields = date as { year?: unknown; month?: unknown };
  if (typeof fields.year !== 'number' || typeof fields.month !== 'number') return '邸报 · 通政使司发抄';
  return `邸报 · ${fields.year} 年 ${fields.month} 月 · 通政使司发抄`;
}

export function ReportModal(props: {
  text: string;
  record: Record<string, unknown> | undefined;
  onClose: () => void;
}) {
  return <section className="fullscreen-layer" role="dialog" aria-modal="true" aria-label="邸报">
    <div className="fullscreen-scrim" onClick={props.onClose} />
    <div className="fullscreen-modal modal-bg-gazette modal-layout-bare">
      <header className="modal-header modal-header-bare">
        <div className="modal-header-actions">
          <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
        </div>
      </header>
      <div className="gazette-shell">
        <article className="gazette-document modal-scroll">
          <div className="gazette-masthead">
            <b>邸报</b>
            <span>{gazetteMasthead(props.record)}</span>
          </div>
          <div className="memorial-text"><MarkdownText>{props.text}</MarkdownText></div>
        </article>
        <div className="gazette-dismiss">
          <button type="button" className="gazette-dismiss-btn" onClick={props.onClose}>朕已知悉</button>
        </div>
      </div>
    </div>
  </section>;
}
