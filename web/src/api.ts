import type { Action, Records, Snapshot } from './types';

type ActionResult = Partial<Pick<Snapshot, 'save' | 'navigation'>>;

export const disconnected = '连不上游戏服务';

export async function request(path: RequestInfo | URL, options?: RequestInit): Promise<Response> {
  const response = await fetch(path, options).catch(cause => { throw new Error(disconnected, { cause }); });
  if (!response.ok) throw new Error(await response.text());
  return response;
}

async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await request(path, options);
  // Actions without a response body return 204; /stream supplies their state.
  return response.status === 204 ? {} as T : response.json() as Promise<T>;
}
export const records = () => api<Records>('/records');
export const act = (action: Action) => api<ActionResult>('/actions', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(action),
});
