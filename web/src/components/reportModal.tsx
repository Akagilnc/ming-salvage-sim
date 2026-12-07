import { GazetteDocument, gazetteRecordMasthead } from './gazetteDocument';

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
        <GazetteDocument masthead={gazetteRecordMasthead(props.record)} text={props.text} />
        <div className="gazette-dismiss">
          <button type="button" className="gazette-dismiss-btn" onClick={props.onClose}>朕已知悉</button>
        </div>
      </div>
    </div>
  </section>;
}
