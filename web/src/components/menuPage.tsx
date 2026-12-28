import React from 'react';
import type { Action, Configuration, Panel, Settings, Snapshot } from '../types';

const labels = { model: '模型', base_url: 'API 地址' };

export function SettingsForm({ initial, requiredSettings, onSave }: {
  initial: Configuration; requiredSettings: Snapshot['required_settings']; onSave: (settings: Configuration) => void;
}) {
  const [value, setValue] = React.useState(initial);
  return <form className="settings" onSubmit={event => { event.preventDefault(); onSave(value); }}>
    {(['main', 'month', 'light'] as const).map(slot => {
      const key = slot === 'light' ? 'light_model' : 'month_model';
      const channel = slot === 'main' ? value : value[key] ?? { backend: '', interface: 'responses', model: '', base_url: '', api_key: '', effort: '' };
      const update = (patch: Partial<Settings>) => setValue(slot === 'main' ? { ...value, ...patch } : { ...value, [key]: { ...channel, ...patch } });
      const required = requiredSettings[channel.backend] ?? [];
      return <fieldset key={slot}>
        <legend>{slot === 'main' ? '主模型' : slot === 'month' ? '过月模型' : '过月轻环节模型'}</legend>
        {slot === 'month' && <p className="menu-hint">不填或没填全时，过月模型沿用主模型。</p>}
        {slot === 'light' && <p className="menu-hint">用于京中见闻、旨意回音、排案头、天下事等整理环节；不填或没填全时沿用过月模型（推荐同模型 low 档）。</p>}
        <label>后端<select value={channel.backend} onChange={event => update({ backend: event.target.value as Settings['backend'] })}>
          {slot !== 'main' && <option value="">{slot === 'month' ? '沿用主模型' : '沿用过月模型'}</option>}
          <option value="api">OpenAI 兼容 API</option><option value="claude-cli">Claude 命令行宿主</option><option value="codex">Codex 订阅</option><option value="grok">Grok 订阅</option><option value="pi">Pi 订阅</option>
        </select></label>
        <label>{labels.model}{required.includes('model') && '（必填）'}<input required={slot === 'main' && required.includes('model')} value={channel.model} onChange={event => update({ model: event.target.value })} /></label>
        {channel.backend === 'api' && <>
          <label>接口<select value={channel.interface} onChange={event => update({ interface: event.target.value as Settings['interface'] })}>
            <option value="responses">OpenAI 官方（Responses）</option><option value="chat">其他兼容服务（Chat Completions）</option>
          </select></label>
          <label>{labels.base_url}（必填）<input required={slot === 'main' && required.includes('base_url')} type="url" value={channel.base_url} onChange={event => update({ base_url: event.target.value })} /></label>
          <label>API Key<input type="password" autoComplete="off" value={channel.api_key} onChange={event => update({ api_key: event.target.value })} /></label>
        </>}
        <label>档位<input value={channel.effort} placeholder="留空用宿主默认档" onChange={event => update({ effort: event.target.value })} /></label>
      </fieldset>;
    })}
    <button type="submit" className="secondary-action">保存设置</button>
  </form>;
}

function currentBackend(settings: Settings): string {
  if (settings.backend === 'api') return `${settings.base_url} · ${settings.model}`;
  return `CLI · ${settings.backend}${settings.model ? ` · ${settings.model}` : ''}`;
}

export function MenuPage({ snapshot, onAction, busy, alert, panel, setPanel }: {
  snapshot: Snapshot; onAction: (action: Action) => void; busy: boolean; alert: React.ReactNode;
  panel: Panel; setPanel: (panel: Panel) => void;
}) {
  function enter(action: 'new' | 'continue' | 'load', save?: string) {
    if (snapshot.missing_settings.length) setPanel('settings');
    else if (action === 'load' && !save) setPanel('saves');
    else void onAction({ action, save });
  }
  let saveButtons: React.ReactNode;
  if (panel === 'saves') {
    const saveTime = new Intl.DateTimeFormat(undefined, {
      year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 3,
    });
    saveButtons = snapshot.saves.map(save => <li key={save.name}><button onClick={() => enter('load', save.name)}><span className="save-name">{saveTime.format(save.saved_at)}</span></button></li>);
  }
  return <div className="menu-screen">
    <div className="menu-poster">
      <img src="/steam_assets/主宣传图.jpg" alt="残明朱批：崇祯" />
    </div>
    <header className="menu-header">
      <h1 className="menu-title">
        <img className="menu-logo" src="/steam_assets/game-logo.png" alt="残明朱批：崇祯" />
      </h1>
      <p className="menu-tagline">「朕已知悉」</p>
    </header>
    <div className="menu-panel">
      {!panel && alert}
      <nav className="menu-buttons" aria-label="开局菜单">
        <button className="menu-btn primary" disabled={busy} onClick={() => enter('new')}>新开一局</button>
        <button className="menu-btn" disabled={busy} onClick={() => enter('continue')}>继续</button>
        <button className="menu-btn" disabled={busy} onClick={() => enter('load')}>读取存档 {snapshot.saves.length ? `(${snapshot.saves.length})` : ''}</button>
        <div className="menu-divider" />
        <button className="menu-btn subtle" disabled={busy} onClick={() => setPanel('settings')}>设置</button>
      </nav>
      {snapshot.missing_settings.length === 0 && <div className="menu-llm-info">当前后端：{currentBackend(snapshot.settings)}</div>}
    </div>
    {panel === 'settings' && <div className="menu-modal-bg">
      <div className="menu-modal">
        {alert}
        {snapshot.missing_settings.length > 0 && <p className="menu-notice" role="alert">主模型缺少：{snapshot.missing_settings.map(key => labels[key]).join('、')}</p>}
        <h2>设置</h2>
        <SettingsForm initial={snapshot.settings} requiredSettings={snapshot.required_settings} onSave={settings => {
          void onAction({ action: 'settings', settings });
        }} />
        <div className="menu-modal-actions">
          <button onClick={() => setPanel(null)}>关闭</button>
        </div>
      </div>
    </div>}
    {panel && panel !== 'settings' && <div className="menu-modal-bg">
      <div className="menu-modal">
        {alert}
        <h2>读取存档</h2>
        {snapshot.saves.length === 0 && <p className="menu-empty">没有存档</p>}
        {panel === 'saves' && snapshot.saves.length > 0 && <ul className="menu-save-list">{saveButtons}</ul>}
        <div className="menu-modal-actions">
          <button onClick={() => setPanel(null)}>关闭</button>
        </div>
      </div>
    </div>}
  </div>;
}
