const labels = {
  ready: 'Ready', partial: 'Partial', unavailable: 'Unavailable', disabled: 'Off',
  unconfigured: 'Setup required', not_applicable: 'No linked evidence', failed: 'Failed', mock: 'Demo',
};

function element(tag, content, className) {
  const node = document.createElement(tag);
  if (content != null) node.textContent = content;
  if (className) node.className = className;
  return node;
}

function sourceLink(value, label = 'Open source ↗') {
  try {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
    const link = element('a', label);
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    return link;
  } catch {
    return null;
  }
}

class ContextInspector extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: 'open'});
  }

  connectedCallback() {
    if (Object.hasOwn(this, 'context')) {
      const value = this.context;
      delete this.context;
      this.context = value;
    } else {
      this.render();
    }
  }

  set context(value) {
    if (this._context === value) return;
    this._context = value;
    this.render();
  }

  get context() { return this._context; }

  renderItem(item) {
    const entry = element('article');
    const title = element('div', null, 'item-title');
    title.append(element('strong', item.title || item.id), element('code', item.id));
    const metadata = [
      item.included ? 'Included in context' : 'Excluded from context',
      item.truncated ? 'Excerpt' : null,
      item.revision ? 'Commit ' + item.revision.slice(0, 8) : null,
      item.version ? 'Version ' + item.version : null,
      item.repository || null, item.branch || null, item.path || null, item.lines || null,
    ].filter(Boolean).join(' · ');
    entry.append(title, element('p', metadata, 'muted'));
    const link = sourceLink(item.url);
    if (link) entry.append(link);
    if (item.reason) entry.append(element('p', item.reason, 'warning'));
    if (item.text) {
      const excerpt = element('details', null, 'excerpt');
      excerpt.append(element('summary', 'Read evidence'), element('pre', item.text));
      entry.append(excerpt);
    }
    if (item.citations?.length) {
      const list = element('ul', null, 'citations');
      for (const citation of item.citations) {
        const description = [citation.source, citation.file_path, citation.breadcrumb,
          citation.section_header, citation.page_number == null ? null : 'page ' + citation.page_number]
          .filter(Boolean).join(' · ');
        const row = element('li');
        row.append(sourceLink(citation.url, description || 'Open citation ↗') || element('span', description));
        list.append(row);
      }
      entry.append(list);
    }
    return entry;
  }

  render() {
    const root = this.shadowRoot;
    root.replaceChildren();
    const data = this._context;
    if (!data) return;
    const styles = element('style', `
      :host{display:block;color:inherit;font:inherit}
      .panel{color:var(--ink);overflow:hidden}
      p{margin:0}
      .metrics{display:flex;gap:14px;flex-wrap:wrap;padding:2px 0 8px}.metrics span,.muted,.citations{font-size:11px;color:var(--muted,#56645d)}
      .body{padding:0}.source+.source,.prompt{border-top:1px solid var(--line,#dce4e0)}
      summary{cursor:pointer;font-weight:650;font-size:12px;padding:12px 0}
      .source>summary{display:flex;justify-content:space-between;gap:8px;align-items:center;list-style:none}
      .source>summary::-webkit-details-marker{display:none}
      .source>summary::before{content:'›';transition:transform .15s;color:var(--muted,#56645d)}
      .source[open]>summary::before{transform:rotate(90deg)}
      .source-name{flex:1}.badge{border:1px solid var(--line,#dce4e0);border-radius:999px;padding:3px 8px;font-size:10px;white-space:nowrap}
      .badge.ready{color:var(--green,#227455)}.warning{font-size:12px;color:var(--ink,#71491e);margin:5px 0 8px}
      article{padding:10px 12px;margin:0 0 8px;border-radius:9px;background:var(--dlc-tint,#f3f7f5);font-size:12px;overflow-wrap:anywhere}
      article a{display:inline-block;margin-top:6px} a{color:var(--green,#227455)}
      .item-title{display:flex;justify-content:space-between;gap:8px;margin-bottom:4px}
      .item-title code{color:var(--muted,#56645d);white-space:nowrap}
      pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:270px;overflow:auto;font:12px/1.55 ui-monospace,monospace;margin:0;padding:8px;background:var(--dlc-surface,#fff);border-radius:6px}
      .citations{padding-left:16px}.prompt article:last-child{margin-bottom:0}
      :focus-visible{outline:2px solid var(--green,#227455);outline-offset:3px}
    `);
    const panel = element('section', null, 'panel');
    const metrics = element('div', null, 'metrics');
    const time = data.collected_at ? new Date(data.collected_at) : null;
    metrics.append(element('span', `${Math.round(data.elapsed_ms || 0)} ms retrieval`));
    if (time && !Number.isNaN(time.valueOf())) metrics.append(element('span', 'Fetched ' + time.toLocaleTimeString()));
    const body = element('div', null, 'body');

    for (const source of data.sources || []) {
      const section = element('details', null, 'source');
      const heading = element('summary');
      heading.append(element('span', source.source, 'source-name'),
        element('span', `${source.items?.length || 0} items · ${(source.items || []).filter(item => item.included).length} included`, 'muted'),
        element('span', labels[source.status] || source.status, 'badge ' + source.status));
      section.append(heading);
      if (source.warning) section.append(element('p', source.warning, 'warning'));
      for (const item of source.items || []) section.append(this.renderItem(item));
      body.append(section);
    }
    const prompt = element('details', null, 'prompt');
    prompt.append(element('summary', 'Review context sent to Copilot'));
    for (const item of data.prompt_items || []) {
      prompt.append(this.renderItem({...item, included: true}));
    }
    if (!data.prompt_items?.length) prompt.append(element('p', 'No text evidence was included.', 'muted'));
    body.append(prompt);
    panel.append(metrics, body);
    root.append(styles, panel);
  }
}

if (!customElements.get('aidlc-context-inspector')) {
  customElements.define('aidlc-context-inspector', ContextInspector);
}
