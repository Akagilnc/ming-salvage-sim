import React from 'react';

function portraitSrc(name: string): string {
  return `/portraits/minister_${encodeURIComponent(name)}.png`;
}

export function VanishingImage(props: { name: string; framed: boolean; onFailure?: (failed: true) => void }) {
  const [status, setStatus] = React.useState<'loading' | 'ready' | 'failed'>('loading');
  const ref = React.useRef<HTMLImageElement>(null);
  React.useEffect(() => {
    const el = ref.current;
    if (el?.complete) setStatus(el.naturalWidth > 0 ? 'ready' : 'failed');
  }, []);
  React.useEffect(() => {
    if (status === 'failed') props.onFailure?.(true);
  }, [status, props.onFailure]);
  if (!props.name.trim() || status === 'failed') return null;
  const image = <img ref={ref} src={portraitSrc(props.name)} alt="" className={status === 'loading' ? 'portrait-loading' : undefined}
    onLoad={() => setStatus('ready')} onError={() => setStatus('failed')} />;
  return props.framed ? <span className="p-avatar">{image}</span> : image;
}
