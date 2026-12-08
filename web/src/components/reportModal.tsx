import type { ReactNode } from 'react';
import { GazetteShell, gazetteRecordMasthead } from './gazetteDocument';

export function ReportModal(props: {
  text: string;
  record: Record<string, unknown> | undefined;
  onClose: () => void;
  alert: ReactNode;
}) {
  return <section className="fullscreen-layer" role="dialog" aria-modal="true" aria-label="邸报">
    <div className="fullscreen-scrim" onClick={props.onClose} />
    <div className="fullscreen-modal modal-bg-gazette modal-layout-bare">
      <header className="modal-header modal-header-bare">
        <div className="modal-header-actions">
          <button type="button" className="icon-button" aria-label="关闭弹窗" onClick={props.onClose}>✕</button>
        </div>
      </header>
      <GazetteShell masthead={gazetteRecordMasthead(props.record)} text={props.text} onDismiss={props.onClose} alert={props.alert} />
    </div>
  </section>;
}
