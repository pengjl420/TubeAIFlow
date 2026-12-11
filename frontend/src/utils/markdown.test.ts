import { describe, expect, it } from 'vitest'

import { renderMarkdown, renderMarkdownDocument } from './markdown'

describe('renderMarkdown', () => {
  it('renders headings, lists, tables, code blocks, and preserves template variables', () => {
    const source = [
      '# 标准规范',
      '',
      '保留 {{逐字稿}} 占位符与 **加粗**。',
      '',
      '- 条目一',
      '- 条目二',
      '',
      '| 字段 | 说明 |',
      '| --- | --- |',
      '| title | 标题 |',
      '',
      '```json',
      '{"ok": true}',
      '```',
    ].join('\n')

    const html = renderMarkdown(source)
    expect(html).toContain('<h1 id="md-heading-0">标准规范</h1>')
    expect(html).toContain('{{逐字稿}}')
    expect(html).toContain('<strong>加粗</strong>')
    expect(html).toContain('<ul>')
    expect(html).toContain('<table>')
    expect(html).toContain('<code class="language-json">')
    expect(html).toContain('data-copy-code')
    expect(html).toContain('md-code-header')
  })

  it('extracts multi-level headings with stable ids for TOC navigation', () => {
    const source = [
      '# 阶段 1 — 本集策划',
      '## 1.1 **核心**大纲',
      '### 1.1.1 细节说明',
      '## 1.2 校验清单',
    ].join('\n\n')

    const doc = renderMarkdownDocument(source)
    expect(doc.headings).toEqual([
      { id: 'md-heading-0', level: 1, text: '阶段 1 — 本集策划' },
      { id: 'md-heading-1', level: 2, text: '1.1 核心大纲' },
      { id: 'md-heading-2', level: 3, text: '1.1.1 细节说明' },
      { id: 'md-heading-3', level: 2, text: '1.2 校验清单' },
    ])
    expect(doc.html).toContain('id="md-heading-2"')
  })

  it('escapes raw HTML and XML-like prompt tags instead of injecting executable markup', () => {
    const source = '<context>正文</context>\n\n<script>alert(1)</script>'
    const html = renderMarkdown(source)
    expect(html).not.toContain('<script>')
    expect(html).toContain('&lt;context&gt;')
    expect(html).toContain('&lt;script&gt;alert(1)&lt;/script&gt;')
  })

  it('allows safe links with noopener and strips unsafe javascript links', () => {
    const html = renderMarkdown('[官网](https://example.com) 与 [危险](javascript:alert(1))')
    expect(html).toContain('href="https://example.com"')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('rel="noopener noreferrer"')
    expect(html).not.toContain('javascript:')
    expect(html).toContain('危险')
  })

  it('returns empty string for whitespace-only input', () => {
    expect(renderMarkdown('   \n\t ')).toBe('')
  })
})
