const stageNames = {
  load_story: 'Story context', architecture: 'Proposed plan', human_approval: 'Plan review',
  plan: 'Implementation tasks', develop: 'Code changes', implementation_review: 'Implementation review',
  tests: 'Build and tests', code_approval: 'Code review', publish: 'Feature branch push',
  quality: 'CI and SonarQube', quality_review: 'Quality review', final_decision: 'Delivery decision',
};

class RunMetrics extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: 'open'});
    this.addEventListener('beforetoggle', event => {
      if (event.target === this && event.newState === 'open') this.shadowRoot.querySelector('details').open = true;
    });
  }

  connectedCallback() {
    if (Object.hasOwn(this, 'events')) {
      const value = this.events;
      delete this.events;
      this.events = value;
    } else this.render();
  }

  set events(events) {
    this._events = events;
    this.render();
  }
  get events() { return this._events; }

  render() {
    const rows = (this._events || []).filter(event => event.event === 'completed' &&
      typeof event.stage === 'string' && Number.isFinite(event.duration_ms));
    const key = rows.map(row => `${row.id}:${row.stage}:${row.duration_ms}`).join(',');
    if (key === this.key) return;
    this.key = key;
    const wasOpen = this.shadowRoot.querySelector('details')?.open || false;
    const styles = document.createElement('style');
    styles.textContent = `
      :host{display:block;color:var(--ink)}
      :host(:popover-open){background:var(--dlc-surface);border:1px solid var(--line);border-radius:12px}
      details{border:1px solid var(--line);border-radius:12px;background:var(--dlc-surface);overflow:hidden}
      summary{display:flex;align-items:center;gap:12px;padding:13px 16px;font-size:12px;font-weight:650;cursor:pointer;list-style:none}
      summary::-webkit-details-marker{display:none}
      summary::before{content:'›';color:var(--muted);font-size:16px;transition:transform .15s ease}
      details[open]>summary::before{transform:rotate(90deg)}
      summary small{margin-left:auto;font-size:11px;color:var(--muted);font-weight:500}
      ul{margin:0;padding:0 16px 10px;list-style:none}
      li{display:grid;grid-template-columns:minmax(0,1fr) minmax(30px,70px) 63px;gap:12px;align-items:center;
        padding:8px 0;border-top:1px solid var(--line);font-size:11px}
      progress{width:100%;height:5px;accent-color:var(--red)}
      time{text-align:right;color:var(--muted);font-variant-numeric:tabular-nums}
      p{padding:0 16px 12px;color:var(--muted);font-size:11px}
    `;
    const details = document.createElement('details');
    details.open = wasOpen;
    const heading = document.createElement('summary');
    heading.append('Execution timings');
    const count = document.createElement('small');
    count.textContent = rows.length === 1 ? '1 recorded stage' : `${rows.length} recorded stages`;
    heading.append(count);
    heading.append(document.createElement('slot'));
    details.append(heading);
    const list = document.createElement('ul');
    const maximum = Math.max(1, ...rows.map(row => row.duration_ms));
    for (const row of rows) {
      const item = document.createElement('li');
      const name = document.createElement('span');
      name.textContent = stageNames[row.stage] || row.stage.replaceAll('_', ' ');
      const bar = document.createElement('progress');
      bar.max = maximum;
      bar.value = row.duration_ms;
      bar.setAttribute('aria-hidden', 'true');
      const time = document.createElement('time');
      time.textContent = row.duration_ms < 1000 ? `${row.duration_ms} ms` : `${(row.duration_ms / 1000).toFixed(1)} s`;
      item.append(name, bar, time);
      list.append(item);
    }
    if (rows.length) details.append(list);
    else {
      const empty = document.createElement('p');
      empty.textContent = 'Stage durations appear as work completes.';
      details.append(empty);
    }
    this.shadowRoot.replaceChildren(styles, details);
  }
}

if (!customElements.get('aidlc-run-metrics')) customElements.define('aidlc-run-metrics', RunMetrics);
