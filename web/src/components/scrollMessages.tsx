import { MarkdownText } from './markdownText';
import type { Turn } from '../types';

interface Block { speaker: string; text: string }

// These are the explicit scene display markers, not inferred prose semantics.
export function sceneBlocks(text: string, streaming = false): Block[] {
  const blocks: Block[] = [];
  const lines = text.split('\n');
  for (const [index, line] of lines.entries()) {
    if (streaming && index === lines.length - 1 && line.startsWith('【') && !line.includes('】')) continue;
    const end = line.startsWith('【') ? line.indexOf('】') : -1;
    if (end > 0) blocks.push({ speaker: line.slice(1, end), text: line.slice(end + 1) });
    else if (blocks.length) blocks[blocks.length - 1].text += '\n' + line;
    else blocks.push({ speaker: '', text: line });
  }
  return blocks;
}

export function lastSpeaker(blocks: Block[], hall: string[]): string {
  let speaker = '';
  for (const block of blocks) {
    if (hall.includes(block.speaker) && block.speaker !== '王承恩') speaker = block.speaker;
  }
  return speaker;
}

// Speech, whisper, edict and narration. sceneBlocks still splits the text, one marker per block.
function blockForm(speaker: string): { className: string; who?: string } {
  if (speaker === '王承恩·低语') return { className: 'p-whisper', who: '王承恩' };
  if (speaker === '旁白' || !speaker) return { className: 'p-narr' };
  return { className: 'p-speech p-first', who: speaker };
}

export function EmperorLine(props: { text: string; contextLabel?: string | null }) {
  return <div className="chat-message user">
    <span>朕{props.contextLabel && <small className="ask-reference"> 指着「{props.contextLabel}」</small>}</span>
    <MarkdownText>{props.text}</MarkdownText>
  </div>;
}

export function Scene(props: { blocks: Block[]; streaming?: boolean }) {
  const streaming = props.streaming === true;
  return <div className={streaming ? 'p-scroll p-neutral' : 'p-scroll'}>
    <div className="p-head"><span>殿上</span>{streaming && <span className="p-status-tag">殿上 · 回话中</span>}</div>
    {props.blocks.map((block, index) => {
      const form = blockForm(block.speaker);
      const caret = streaming && index === props.blocks.length - 1 ? ' p-caret' : '';
      return <div key={index} className={`${form.className}${caret}`} data-who={form.who}>
        <MarkdownText streaming={streaming}>{block.text}</MarkdownText>
      </div>;
    })}
  </div>;
}

export function Turns(props: { turns: Turn[]; scenes: Block[][] }) {
  return <>{props.turns.map((turn, index) => <article className="audience-turn" key={turn.id}>
    <EmperorLine text={turn.emperor_words} contextLabel={turn.context_label} />
    <Scene blocks={props.scenes[index]} />
  </article>)}</>;
}

export function ScrollMessages(props: { turns: Turn[] }) {
  return <Turns turns={props.turns} scenes={props.turns.map(turn => sceneBlocks(turn.scene))} />;
}
