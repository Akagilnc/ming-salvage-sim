import type { Interaction } from '../types';

export function FailureRow(props: {
  item: Interaction;
  retryable: boolean;
  disabled: boolean;
  onRetry: () => void;
  form: string;
}) {
  const item = props.item;
  return <div className={props.form} role="alert">
    <span>
      {props.retryable ? (item.payload.type === 'ModelConnectionError' ? '模型连接失败。' : '此处未能完成。') : '退朝前的末轮回话没有落下。'}{item.payload.message}{' '}
      {item.payload.log && <>错误记录：<code>{item.payload.log}</code>，请把它发给作者。</>}
    </span>
    {props.retryable && <button type="button" disabled={props.disabled} onClick={props.onRetry}>重试</button>}
  </div>;
}

// Request and stream errors share one row; each face passes its own row form.
export function RequestNote(props: { streamError: string; error: string; form: string }) {
  if (!props.streamError && !props.error) return null;
  return <div className={props.form} role="alert">
    {props.streamError && <span>{props.streamError}</span>}{props.error && <span>{props.error}</span>}
  </div>;
}
