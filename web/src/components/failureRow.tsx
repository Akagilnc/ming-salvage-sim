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
