import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, it } from 'vitest';
import { renderMarkdown } from '../HelpCenter';

const ARTICLES = join(process.cwd(), '../backend/help_content');

it.each(['#etiket', '####### derin', '#### Dördüncü düzey', '3 gece kalış', '- ', '-', '1.', '`tek', '---x'])('finishes on a line that only looks like markup: %s', (line) => {
  expect(renderMarkdown(`${line}\nsonra`).__html).toContain('sonra');
});

it('renders every help article', () => {
  for (const file of readdirSync(ARTICLES).filter(name => name.endsWith('.md'))) {
    expect(renderMarkdown(readFileSync(join(ARTICLES, file), 'utf8')).__html.length, file).toBeGreaterThan(20);
  }
}, 20000);
