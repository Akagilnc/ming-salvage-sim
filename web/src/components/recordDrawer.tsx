import React, { type ReactNode } from 'react';
import type { Action, Entity, Night, Panel, Records, Snapshot } from '../types';
import { CloseMark } from './deskStudy';
import { SettingsForm } from './menuPage';
import { MarkdownText } from './markdownText';
import { ScrollMessages } from './scrollMessages';

export function panelTitle(panel: Panel): string | null {
  if (panel === 'roster') return '名册';
  if (panel === 'orders') return '旨意去向';
  if (panel === 'history') return '起居录';
  if (panel === 'settings') return '设置';
  return null;
}

type Appointment = { office: string; territory: string; role: string };

function appointments(person: Entity) {
  return (person.data.appointments ?? []) as Appointment[];
}

export function officeLine(person: Entity): string {
  return appointments(person).map(item => `${item.role === 'acting' ? '署' : ''}${item.territory}${item.office}`).join('、') || String(person.data.identity_description ?? '');
}

export function personLine(person: Entity): string {
  return [
    officeLine(person),
    String(person.data.location ?? ''),
    String(person.data.status ?? ''),
  ].filter(Boolean).join(' · ');
}

const BLOCKED_STATUS = new Set(['身故', '已故', '亡故', '下狱', '禁锢']);

function inCapital({ data }: Entity): boolean {
  return !data.location || data.location === '京师';
}

function canSummon(person: Entity): boolean {
  const { transit_to, status } = person.data;
  return inCapital(person) && !transit_to && !BLOCKED_STATUS.has(String(status ?? ''));
}

function unavailableReason(person: Entity): string {
  const { transit_to, status, location } = person.data;
  if (transit_to) return '在途';
  return BLOCKED_STATUS.has(String(status ?? '')) ? String(status) : String(location ?? '不在京师');
}

const MINISTRIES = ['吏部', '户部', '礼部', '兵部', '刑部', '工部'];
const ROSTER_ORDER = [
  '内阁', ...MINISTRIES, '都察院与科道', '翰林与京署', '厂卫与内廷', '南京各部', '地方与边镇',
  '宗室与后宫', '在籍与致仕', '域外与四夷', '民间与其他',
];
const CAPITAL_OFFICES = new Set([
  '翰林院', '詹事府', '国子监', '太常寺', '光禄寺', '太仆寺', '鸿胪寺', '顺天府', '钦天监',
  '太医院', '宗人府', '京营', '上林苑监', '东宫', '中书科', '教坊司', '僧录司', '道录司',
]);

function departmentGroup(department: string): string {
  if (MINISTRIES.includes(department)) return department;
  if (/^(都察院|通政使司|大理寺|行人司|[吏户礼兵刑工]科)$/.test(department)) return '都察院与科道';
  if (CAPITAL_OFFICES.has(department) || /(都督府|兵马指挥司)$/.test(department)) return '翰林与京署';
  const local = /^盐|^(库|织染局|税课局)$/.test(department);
  if (!local && /^(东厂|锦衣卫|惜薪司|钟鼓司|宝钞司|混堂司|尚宝司)$|[监局库庫房]$/.test(department)) return '厂卫与内廷';
  return '地方与边镇';
}

function rosterGroup(person: Entity, officeDepartments: Record<string, string>): string {
  const posts = appointments(person);
  if (posts.some(post => officeDepartments[post.office] === '内阁')) return '内阁';
  if (posts.length) {
    const central = posts.find(post => !post.territory && officeDepartments[post.office]);
    const department = officeDepartments[(central ?? posts[0]).office] ?? '';
    if (department.startsWith('南京')) return '南京各部';
    return central ? departmentGroup(department) : '地方与边镇';
  }

  const description = String(person.data.identity_description ?? '');
  const location = String(person.data.location ?? '');
  if (inCapital(person) && /太监|内官|御前近臣|奉圣夫人/.test(description)) return '厂卫与内廷';
  if (/皇后|妃|贵人|福王|桂王|世子|宗室|亲王/.test(description)) return '宗室与后宫';
  if (/后金|贝勒|巴牙喇|朝鲜|察哈尔/.test(description) || /建州|沈阳|朝鲜|察哈尔/.test(location)) return '域外与四夷';
  if (person.data.status === '罢官' ||
      /^(前(?!景)|原(?!籍))|在籍|家居|致仕|候召|候用|候选|削籍|革职|闲住|丁母?忧|引疾|告归|落职|请告/.test(description)) {
    return '在籍与致仕';
  }
  return '民间与其他';
}

function PersonDetails({ person, departments }: { person: Entity; departments: Record<string, string> }) {
  const posts = appointments(person);
  const { location, transit_to, status, waiting_audience } = person.data;
  const fields = [
    [posts.length ? '官职' : '身份', officeLine(person)],
    ['部院', [...new Set(posts.map(post => departments[post.office]).filter(Boolean))].join('、')],
    ['所在', location], ['正往', transit_to], ['状态', status], ['召对', waiting_audience && '候见'],
  ] as const;
  return <dl className="roster-details">
    {fields.map(([label, value]) => typeof value === 'string' && value &&
      <React.Fragment key={label}><dt>{label}</dt><dd>{value}</dd></React.Fragment>)}
  </dl>;
}

function RosterList(props: {
  people: Entity[];
  officeDepartments: Record<string, string>;
  hall: string[];
  audience: boolean;
  busy: boolean;
  alert: ReactNode;
  onSummon: (name: string) => void;
}) {
  const [expandedId, setExpandedId] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState('');
  const search = query.trim();
  const rows = props.people.map(person => ({
    person, line: officeLine(person), group: rosterGroup(person, props.officeDepartments),
    inHall: props.hall.includes(person.key), summonable: canSummon(person),
  })).sort((a, b) => Number(b.inHall || b.summonable) - Number(a.inHall || a.summonable));

  const groups = new Map(ROSTER_ORDER.map(id => [id, [] as typeof rows]));
  for (const row of rows) groups.get(row.group)!.push(row);
  const visible = [...groups].filter(([, members]) => members.length);
  const first = visible[0]?.[0] ?? '';
  const [openGroup, setOpenGroup] = React.useState<string | null>(first);
  // An empty book can load later. Only an explicit collapse sets null.
  if (openGroup !== null && first && !groups.get(openGroup)?.length) setOpenGroup(first);

  const matches = search ? rows.filter(({ person, line }) => person.key.includes(search) || line.includes(search)) : [];
  const renderRow = ({ person, line, group, inHall, summonable }: typeof rows[number]) => <div key={person.id} className="right-drawer-row right-drawer-row-minister">
    <button type="button" className="right-drawer-minister-row" aria-expanded={expandedId === person.id}
      onClick={() => setExpandedId(current => current === person.id ? null : person.id)}>
      <span className="right-drawer-row-name">{person.key}</span>
      {search && <span className="roster-search-category">{group}</span>}
      <span className="right-drawer-minister-office">{line}</span>
      <span className="roster-accordion-chevron" aria-hidden="true" />
    </button>
    {props.audience && (inHall || !summonable
      ? <span className="roster-status-tag">{inHall ? '已在殿' : unavailableReason(person)}</span>
      : <button type="button" className="secondary-action" disabled={props.busy} onClick={() => props.onSummon(person.key)}>宣召</button>)}
    {expandedId === person.id && <PersonDetails person={person} departments={props.officeDepartments} />}
  </div>;

  return <>
    <div className="right-drawer-search">
      <input className="right-drawer-search-input" placeholder="搜索姓名/职位…" value={query} onChange={event => setQuery(event.target.value)} />
    </div>
    {props.alert}
    <div className="right-drawer-list">
      {search ? matches.map(renderRow) : visible.map(([id, members]) => {
        const expanded = openGroup === id;
        return <div key={id} className="roster-accordion-group">
          <button type="button" className="roster-accordion-trigger" aria-expanded={expanded}
            onClick={() => setOpenGroup(prev => prev === id ? null : id)}>
            <span className="roster-accordion-chevron" aria-hidden="true" />
            {id}
            <span className="roster-accordion-count">{members.length}</span>
          </button>
          {expanded && <div className="roster-accordion-panel">{members.map(renderRow)}</div>}
        </div>;
      })}
      {search && !matches.length && <div className="empty-note">无匹配结果。</div>}
    </div>
  </>;
}

function DecreeMeta({ data }: { data: Entity['data'] }) {
  const field = (label: string, value: unknown) => {
    const text = (Array.isArray(value) ? value : [value])
      .map(item => typeof item === 'string' ? item.trim() : '').filter(Boolean).join('、');
    return text && `${label}：${text}`;
  };
  const line = [field('来源', data.origin), field('涉事', data.people), field('承办', data.handler)].filter(Boolean).join(' · ');
  return line ? <div className="right-drawer-row-meta"><MarkdownText>{line}</MarkdownText></div> : null;
}

function DecreeList(props: { book: Records }) {
  return <>
    <p className="right-drawer-row-meta">召对口头所降旨意将于次月编录入册；当月可先于起居录查阅原话。</p>
    {props.book.entities.filter(entity => entity.kind === 'decree').map(entity => <div key={entity.id} className="right-drawer-row right-drawer-row-building">
      <div className="right-drawer-row-name"><MarkdownText>{String(entity.data.text)}</MarkdownText></div>
      <DecreeMeta data={entity.data} />
      {props.book.facts.filter(fact => fact.entity_id === entity.id && fact.kind === 'secret_report' && Boolean(fact.detail.text)).map((fact, index) => <details key={index}>
        <summary>密报 · {String((fact.detail.date as { year: number; month: number }).year)} 年 {String((fact.detail.date as { year: number; month: number }).month)} 月</summary>
        <MarkdownText>{String(fact.detail.text)}</MarkdownText>
      </details>)}
    </div>)}
  </>;
}

function HistoryList(props: { book: Records }) {
  const nights = props.book.entities.filter(entity => entity.kind === 'night')
    .map(entity => ({ id: entity.id, record: entity.data as unknown as Night }))
    .filter(({ record }) => !record.closed || record.turns.length > 0 || record.result === 'unhandled');
  if (!nights.length) return <div className="empty-note">尚无起居记录。</div>;
  return <>
    {nights.map(({ id, record }) => (
      <details key={id} className="right-drawer-row">
        <summary>
          <span className="right-drawer-row-name"><MarkdownText>{[`${record.date.year} 年 ${record.date.month} 月`, record.setting?.time_of_day, record.setting?.location].filter(Boolean).join(' · ')}</MarkdownText></span>
        </summary>
        <ScrollMessages turns={record.turns} />
        {record.result === 'unhandled' && <p className="right-drawer-row-sub">接不住</p>}
      </details>
    ))}
  </>;
}

export function RecordDrawer(props: {
  panel: Panel;
  alert: ReactNode;
  snapshot: Snapshot;
  book: Records;
  people: Entity[];
  hall: string[];
  audience: boolean;
  busy: boolean;
  setPanel: (panel: Panel) => void;
  onAction: (action: Action) => void;
}) {
  const title = panelTitle(props.panel);
  const { setPanel } = props;
  React.useEffect(() => {
    if (title === null) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') setPanel(null);
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [title, setPanel]);
  if (title === null) return null;
  return <>
    <button type="button" className="drawer-scrim" aria-label="收起" onClick={() => props.setPanel(null)} />
    <aside className="right-drawer open">
      <div className="right-drawer-brand">
        <div className="panel-title">{props.panel === 'roster' && <span aria-hidden="true">☆</span>}<span>{title}</span></div>
        <button type="button" className="icon-button" aria-label="收起" onClick={() => props.setPanel(null)}><CloseMark size={16} /></button>
      </div>
      <div className="right-drawer-body">
        {props.panel === 'roster' ? <RosterList people={props.people} officeDepartments={props.book.office_departments ?? {}} hall={props.hall} audience={props.audience} busy={props.busy} alert={props.alert} onSummon={name => {
          props.onAction({ action: 'say', words: `宣${name}。` });
          setPanel(null);
        }} /> : <>
          {props.alert}
          <div className="right-drawer-list">
            {props.panel === 'settings' ? <SettingsForm initial={props.snapshot.settings} requiredSettings={props.snapshot.required_settings} onSave={settings => { void props.onAction({ action: 'settings', settings }); }} /> :
              props.panel === 'orders' ? <DecreeList book={props.book} /> :
                <HistoryList book={props.book} />}
          </div>
        </>}
      </div>
    </aside>
  </>;
}
