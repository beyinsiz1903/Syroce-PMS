import DOMPurify from "dompurify";

// Minimal Markdown renderer for lesson bodies (headings, bold, lists, tables,
// blockquote, paragraphs). No external dependency.
//
// Hazır ders içeriğine örnek olarak konmuş, dersle ilgisi olmayan video
// kimlikleri oynatılmaz; yerine "yakında" kutusu gösterilir. Otellerin kendi
// ders kopyaları da aynı kimliği taşıyabildiği için kontrol burada yapılır.
const PLACEHOLDER_VIDEO_IDS = new Set(["dQw4w9WgXcQ"]);
const VIDEO_LINE = /^@\[(youtube|vimeo)\]\(([^)]+)\)/;

export function hasPlayableVideo(src) {
  return (src || "").split(/\r?\n/).some(line => {
    const match = line.match(VIDEO_LINE);
    return Boolean(match) && !PLACEHOLDER_VIDEO_IDS.has(match[2].trim());
  });
}

const comingSoonVideo = '<div data-testid="academy-video-coming-soon" class="w-full my-6 rounded-xl border border-dashed border-slate-300 bg-slate-50 px-6 py-10 text-center"><p class="text-sm font-semibold text-slate-700">Video yakında eklenecek</p><p class="mt-1 text-sm text-slate-500">Bu dersin yazılı içeriği hazır; videoyu beklemeden devam edebilirsiniz.</p></div>';

export function renderMarkdown(src) {
  if (!src) return {
    __html: ""
  };
  const escape = s => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const inline = s => escape(s)
    .replace(/`([^`]+)`/g, '<code class="px-1 py-0.5 bg-gray-100 rounded text-xs font-mono">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*]+)\*/g, "<em>$1</em>")
    .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img src="$2" alt="$1" class="max-w-full h-auto rounded-md shadow-sm my-4 border border-gray-200" />');
    
  const lines = src.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const ln = lines[i];
    let m;
    
    // Videosu henüz hazırlanmamış ders: @[video-yakinda]
    m = ln.match(VIDEO_LINE);
    if (/^@\[video-yakinda\]/.test(ln) || (m && PLACEHOLDER_VIDEO_IDS.has(m[2].trim()))) {
      out.push(comingSoonVideo);
      i++;
      continue;
    }

    // YouTube Embed: @[youtube](VIDEO_ID)
    m = ln.match(/^@\[youtube\]\(([^)]+)\)/);
    if (m) {
      out.push(`<div class="aspect-video w-full my-6 rounded-xl overflow-hidden shadow-md border border-slate-200 bg-black"><iframe class="w-full h-full" src="https://www.youtube.com/embed/${m[1]}" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen></iframe></div>`);
      i++;
      continue;
    }

    // Vimeo Embed: @[vimeo](VIDEO_ID)
    m = ln.match(/^@\[vimeo\]\(([^)]+)\)/);
    if (m) {
      out.push(`<div class="aspect-video w-full my-6 rounded-xl overflow-hidden shadow-md border border-slate-200 bg-black"><iframe class="w-full h-full" src="https://player.vimeo.com/video/${m[1]}" frameborder="0" allow="autoplay; fullscreen; picture-in-picture" allowfullscreen></iframe></div>`);
      i++;
      continue;
    }

    m = ln.match(/^###\s+(.*)$/);
    if (m) {
      out.push(`<h3 class="text-base font-semibold mt-5 mb-2">${inline(m[1])}</h3>`);
      i++;
      continue;
    }
    m = ln.match(/^##\s+(.*)$/);
    if (m) {
      out.push(`<h2 class="text-lg font-bold mt-6 mb-2 text-slate-800">${inline(m[1])}</h2>`);
      i++;
      continue;
    }
    m = ln.match(/^#\s+(.*)$/);
    if (m) {
      out.push(`<h1 class="text-2xl font-bold mt-2 mb-4 text-slate-900 tracking-tight">${inline(m[1])}</h1>`);
      i++;
      continue;
    }
    if (/^>\s?/.test(ln)) {
      const buf = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^>\s?/, ""));
        i++;
      }
      out.push(`<blockquote class="border-l-4 border-indigo-500 bg-indigo-50/50 pl-4 py-3 my-4 rounded-r-md text-sm text-indigo-900 italic">${inline(buf.join(" "))}</blockquote>`);
      continue;
    }
    if (/^---+\s*$/.test(ln)) {
      out.push('<hr class="my-6 border-slate-200" />');
      i++;
      continue;
    }
    if (/^\s*[-*]\s+/.test(ln)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(`<li class="ml-6 list-disc my-1.5 text-slate-700">${inline(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul class="my-3">${items.join("")}</ul>`);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(ln)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li class="ml-6 list-decimal my-1.5 text-slate-700">${inline(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol class="my-3">${items.join("")}</ol>`);
      continue;
    }
    if (/^\|/.test(ln)) {
      const rows = [];
      while (i < lines.length && /^\|/.test(lines[i])) {
        rows.push(lines[i]);
        i++;
      }
      const html = rows.map((r, idx) => {
        if (/^\|[\s:-]+\|/.test(r)) return "";
        const cells = r.split("|").slice(1, -1).map(c => `<td class="border px-4 py-2 text-sm text-slate-700">${inline(c.trim())}</td>`).join("");
        const tag = idx === 0 ? "th" : "td";
        const replaced = cells.replace(/<td/g, `<${tag}`).replace(/<\/td>/g, `</${tag}>`);
        if (idx === 0) {
          return `<tr class="bg-slate-50 font-medium text-slate-900">${replaced}</tr>`;
        }
        return `<tr>${replaced}</tr>`;
      }).join("");
      out.push(`<div class="overflow-x-auto my-4"><table class="w-full border-collapse border border-slate-200 text-left"><tbody>${html}</tbody></table></div>`);
      continue;
    }
    if (ln.trim() === "") {
      i++;
      continue;
    }
    const buf = [];
    while (i < lines.length && lines[i].trim() !== "" && !/^[#`|>]|^\s*[-*\d]\s+|^---+/.test(lines[i]) && !/^@\[(youtube|vimeo|video-yakinda)\]/.test(lines[i])) {
      buf.push(lines[i]);
      i++;
    }
    out.push(`<p class="my-3 leading-relaxed text-[15px] text-slate-700">${inline(buf.join(" "))}</p>`);
  }
  return {
    __html: DOMPurify.sanitize(out.join("\n"), {
      USE_PROFILES: {
        html: true
      },
      ADD_TAGS: ['iframe', 'img'],
      ADD_ATTR: ['allow', 'allowfullscreen', 'frameborder', 'src', 'alt', 'class']
    })
  };
}
