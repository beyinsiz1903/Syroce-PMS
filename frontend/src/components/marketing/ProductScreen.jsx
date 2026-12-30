import React from 'react';
import { pmsScreens } from './pmsScreens';

/** A real Syroce screen, captured from an invented demo hotel, in a browser-style frame. */
export default function ProductScreen({ name, english = false, priority = false, className = '' }) {
  const { tr, en, ...entry } = pmsScreens[name];
  const { src, width, height } = (english && entry.english) || entry;
  const [title, alt] = english ? en : tr;
  return (
    <figure className={`relative isolate min-w-0 ${className}`}>
      <div aria-hidden className="absolute inset-x-0 -bottom-4 -top-4 -z-10 rounded-[2rem] bg-[radial-gradient(ellipse_at_top,_rgba(34,211,238,0.32),_rgba(59,130,246,0.14)_45%,_transparent_75%)] blur-2xl" />
      <div className="overflow-hidden rounded-2xl border border-white/20 bg-[#0d1a2a] shadow-[0_32px_80px_-24px_rgba(34,211,238,0.35)]">
        <figcaption className="flex items-center gap-3 border-b border-white/10 px-4 py-3">
          <span aria-hidden className="flex shrink-0 gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-rose-400" />
            <span className="h-2.5 w-2.5 rounded-full bg-amber-300" />
            <span className="h-2.5 w-2.5 rounded-full bg-emerald-400" />
          </span>
          <span className="min-w-0 truncate text-sm font-medium text-white">{title}</span>
          <span className="ml-auto shrink-0 rounded-full border border-white/20 px-2.5 py-0.5 text-xs font-medium text-cyan-200">{english ? 'Demo screen' : 'Demo ekranı'}</span>
        </figcaption>
        <a href={src} target="_blank" rel="noopener" aria-label={english ? `Open the ${title} screen full size in a new tab` : `${title} ekranını yeni sekmede büyüt`}>
          <img
            src={src}
            alt={alt}
            width={width}
            height={height}
            loading={priority ? 'eager' : 'lazy'}
            fetchPriority={priority ? 'high' : undefined}
            decoding="async"
            className="aspect-[5/4] w-full bg-white object-cover object-left-top sm:aspect-auto sm:h-auto"
          />
        </a>
      </div>
    </figure>
  );
}
