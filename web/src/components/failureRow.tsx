import type { Interaction } from '../types';

function failureText(item: Interaction, retryable: boolean) {
  if (!retryable) return '退朝前的末轮回话没有落下。';
  if (item.payload.type === 'ModelConnectionError') return '模型连接失败。';
  return item.action === 'say' ? '此句未能送达，可重试或放弃此句改口。' : '此处未能完成。';
}

export function FailureRow(props: {
  item: Interaction;
  retryable: boolean;
  disabled: boolean;
  onRetry: () => void;
  onDiscard?: () => void;
  form: string;
}) {
  const item = props.item;
  return <div className={props.form} role="alert">
    <div>
      {failureText(item, props.retryable)}
      {(item.payload.message || item.payload.log) && <details>
        <summary>详情</summary>
        {item.payload.message && <div>{item.payload.message}</div>}
        {item.payload.log && <>错误记录：<code>{item.payload.log}</code>，请把它发给作者。</>}
      </details>}
    </div>
    {props.retryable && <button type="button" disabled={props.disabled} onClick={props.onRetry}>重试</button>}
    {props.retryable && item.action === 'say' && props.onDiscard &&
      <button type="button" disabled={props.disabled} onClick={props.onDiscard}>放弃此句</button>}
  </div>;
}

// Request and stream errors share one row; each face passes its own row form.
export function RequestNote(props: { streamError: string; error: string; form: string }) {
  if (!props.streamError && !props.error) return null;
  return <div className={props.form} role="alert">
    {props.streamError && <span>{props.streamError}</span>}{props.error && <span>{props.error}</span>}
  </div>;
}
