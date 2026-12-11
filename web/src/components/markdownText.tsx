import Markdown from 'react-markdown';
import remarkCjkFriendly from 'remark-cjk-friendly';
import remend from 'remend';

// `links={false}` keeps link text but drops the anchor, for text set inside a button.
export function MarkdownText({ children, streaming = false, links = true }: { children: string; streaming?: boolean; links?: boolean }) {
  return <Markdown remarkPlugins={[remarkCjkFriendly]} disallowedElements={links ? [] : ['a']} unwrapDisallowed>
    {streaming ? remend(children) : children}
  </Markdown>;
}
