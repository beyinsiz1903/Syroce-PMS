import { describe, expect, it } from 'vitest';
import { hasPlayableVideo, renderMarkdown } from '@/lib/academyMarkdown';

const dom = (src) => {
  const el = document.createElement('div');
  el.innerHTML = renderMarkdown(src).__html;
  return el;
};

describe('academy lesson videos', () => {
  it.each(['@[youtube](dQw4w9WgXcQ)', '@[video-yakinda]'])('shows a coming-soon box for %s', (line) => {
    const el = dom(`# Ders\n\n${line}\n\nYazılı içerik`);
    expect(el.querySelector('iframe')).toBeNull();
    expect(el.innerHTML).not.toContain('dQw4w9WgXcQ');
    expect(el.textContent).toContain('Video yakında eklenecek');
    expect(el.textContent).toContain('Yazılı içerik');
    expect(hasPlayableVideo(line)).toBe(false);
  });

  it('still embeds a real lesson video', () => {
    const el = dom('@[youtube](abc123XYZ_0)');
    expect(el.querySelector('iframe').getAttribute('src')).toBe('https://www.youtube.com/embed/abc123XYZ_0');
    expect(hasPlayableVideo('Giriş\n@[youtube](abc123XYZ_0)')).toBe(true);
    expect(hasPlayableVideo(null)).toBe(false);
  });
});
