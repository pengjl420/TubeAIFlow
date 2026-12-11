import DOMPurify from 'dompurify'
import { Marked, type Tokens } from 'marked'

const SAFE_URL_PROTOCOLS = new Set(['http:', 'https:', 'mailto:'])

export interface MarkdownHeading {
  id: string
  level: number
  text: string
}

export interface RenderedMarkdownDocument {
  html: string
  headings: MarkdownHeading[]
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function decodeHtmlText(html: string): string {
  return html
    .replace(/<[^>]+>/g, '')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&')
    .trim()
}

function sanitizeHref(href: string | null | undefined): string | null {
  if (!href) return null
  const trimmed = href.trim()
  if (!trimmed) return null
  if (trimmed.startsWith('#')) return trimmed
  try {
    const parsed = new URL(trimmed, 'https://example.invalid')
    if (SAFE_URL_PROTOCOLS.has(parsed.protocol)) return trimmed
  } catch {
    return null
  }
  return null
}

function createMarkdownEngine(headings: MarkdownHeading[]) {
  return new Marked({
    gfm: true,
    breaks: true,
    renderer: {
      // Prompt templates often contain XML-like tags such as <context> or <output>.
      // Escaping raw HTML keeps them readable while preventing raw HTML injection.
      html(token: Tokens.HTML | Tokens.Tag) {
        return escapeHtml(token.text)
      },
      heading(this: { parser: { parseInline(tokens: Tokens.Generic[]): string } }, token: Tokens.Heading) {
        const innerHtml = this.parser.parseInline(token.tokens)
        const id = `md-heading-${headings.length}`
        const text = decodeHtmlText(innerHtml) || token.text.trim()
        headings.push({ id, level: token.depth, text })
        return `<h${token.depth} id="${id}">${innerHtml}</h${token.depth}>\n`
      },
      link(this: { parser: { parseInline(tokens: Tokens.Generic[]): string } }, token: Tokens.Link) {
        const label = this.parser.parseInline(token.tokens)
        const safeHref = sanitizeHref(token.href)
        if (!safeHref) return label
        const titleAttr = token.title ? ` title="${escapeHtml(token.title)}"` : ''
        return `<a href="${escapeHtml(safeHref)}"${titleAttr} target="_blank" rel="noopener noreferrer">${label}</a>`
      },
      image(token: Tokens.Image) {
        const safeHref = sanitizeHref(token.href)
        const alt = escapeHtml(token.text ?? '')
        if (!safeHref) return alt
        const titleAttr = token.title ? ` title="${escapeHtml(token.title)}"` : ''
        return `<img src="${escapeHtml(safeHref)}" alt="${alt}"${titleAttr} loading="lazy" />`
      },
      code(token: Tokens.Code) {
        const lang = (token.lang ?? '').trim().split(/\s+/)[0] ?? ''
        const langClass = lang ? ` class="language-${escapeHtml(lang)}"` : ''
        const langLabel = lang ? `<span class="md-code-lang">${escapeHtml(lang)}</span>` : '<span class="md-code-lang">文本</span>'
        return [
          '<div class="md-code-block">',
          `<div class="md-code-header">${langLabel}<button type="button" class="md-copy-btn" data-copy-code>复制</button></div>`,
          `<pre><code${langClass}>${escapeHtml(token.text)}</code></pre>`,
          '</div>',
        ].join('')
      },
    },
  })
}

export function renderMarkdownDocument(source: string): RenderedMarkdownDocument {
  if (!source.trim()) return { html: '', headings: [] }
  const headings: MarkdownHeading[] = []
  const engine = createMarkdownEngine(headings)
  const rawHtml = engine.parse(source, { async: false })
  const html = typeof window !== 'undefined' && typeof DOMPurify.sanitize === 'function'
    ? DOMPurify.sanitize(rawHtml, {
      ADD_TAGS: ['button'],
      ADD_ATTR: ['id', 'target', 'rel', 'loading', 'type', 'data-copy-code'],
    })
    : rawHtml
  return { html, headings }
}

export function renderMarkdown(source: string): string {
  return renderMarkdownDocument(source).html
}
