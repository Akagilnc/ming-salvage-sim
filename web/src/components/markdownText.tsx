import Markdown from 'react-markdown';
import remarkCjkFriendly from 'remark-cjk-friendly';
import remend from 'remend';
import { glossaryComponents } from './glossaryText';

export function MarkdownText({ children, streaming = false, glossary = false }: { children: string; streaming?: boolean; glossary?: boolean }) {
  return <Markdown components={glossary ? glossaryComponents : undefined} remarkPlugins={[remarkCjkFriendly]}>{streaming ? remend(children) : children}</Markdown>;
}
