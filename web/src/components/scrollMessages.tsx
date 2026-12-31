import { MarkdownText } from './markdownText';
import { VanishingImage } from './vanishingImage';
import type { Turn } from '../types';

interface Block { speaker: string; text: string }

// These are the explicit scene display markers, not inferred prose semantics.
export function sceneBlocks(text: string, streaming = false): Block[] {
  const blocks: Block[] = [];
  const lines = text.split('\n');
  for (const [index, line] of lines.entries()) {
    if (streaming && index === lines.length - 1 && line.startsWith('【') && !line.includes('】')) continue;
    const end = line.startsWith('【') ? line.indexOf('】') : -1;
    const previous = blocks.at(-1);
    const speaker = end > 0 ? line.slice(1, end) : '';
    const body = line.slice(end + 1);
    if (previous && (end < 0 || (speaker === '旨' && previous.speaker === '旨'))) {
      previous.text += '\n' + body;
    } else {
      blocks.push({ speaker, text: body });
    }
  }
  return blocks;
}

function speakerName(speaker: string): string {
  return speaker.replace(/·低语$/, '').trim();
}

export function lastSpeaker(blocks: Block[], hall: string[]): string {
  for (let i = blocks.length - 1; i >= 0; i--) {
    const name = speakerName(blocks[i].speaker);
    if (hall.includes(name)) return name;
  }
  return '';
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
      const name = speakerName(block.speaker);
      const narration = !name || name === '旁白';
      const whisper = block.speaker.endsWith('·低语');
      const className = narration ? 'p-narr' : whisper ? 'p-whisper' : 'p-speech p-first';
      const caret = streaming && index === props.blocks.length - 1 ? ' p-caret' : '';
      return <div key={index} className={`${className}${caret}`} data-who={narration ? undefined : name}>
        {!narration && <div className="p-speaker">
          {name !== '旨' && <VanishingImage key={name} name={name} framed />}
          {name}{whisper && ' · 低语'}
        </div>}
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
