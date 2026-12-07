let loading;
const language = path => ({
  ts:'typescript', tsx:'typescript', js:'javascript', jsx:'javascript', java:'java', kt:'kotlin',
  py:'python', json:'json', html:'html', scss:'scss', css:'css', xml:'xml', yml:'yaml',
  yaml:'yaml', md:'markdown', sql:'sql', go:'go', rs:'rust', sh:'shell', cs:'csharp',
})[path.split('.').pop()?.toLowerCase()] || 'plaintext';

function registerThemes(api) {
  api.editor.defineTheme('aidlc-midnight', {base:'vs-dark', inherit:true, rules:[
    {token:'comment',foreground:'9DAACB',fontStyle:'italic'},
    {token:'keyword',foreground:'C5ACFF'}, {token:'string',foreground:'A9E6C0'},
  ], colors:{
    'editor.background':'#141C32','editor.foreground':'#E1E8FD','editorGutter.background':'#161F35',
    'editorLineNumber.foreground':'#98A6C7','editorLineNumber.activeForeground':'#FFFFFF',
    'editor.lineHighlightBackground':'#26334E','editor.selectionBackground':'#554F8E',
    'diffEditor.insertedLineBackground':'#153C35','diffEditor.removedLineBackground':'#472935',
    'diffEditor.insertedTextBackground':'#286453','diffEditor.removedTextBackground':'#774256',
    'diffEditor.unchangedRegionBackground':'#25304A','diffEditor.unchangedRegionForeground':'#B5C3E2',
  }});
  api.editor.defineTheme('aidlc-light', {base:'vs', inherit:true, rules:[], colors:{
    'editor.background':'#FEFEFF','editor.foreground':'#202A42','editorGutter.background':'#F7F8FC',
    'editorLineNumber.foreground':'#5B6580','editor.lineHighlightBackground':'#F0EDFC',
    'diffEditor.insertedLineBackground':'#E1F6E9','diffEditor.removedLineBackground':'#FBE8EB',
    'diffEditor.insertedTextBackground':'#BBE9CB','diffEditor.removedTextBackground':'#F4BDC9',
    'diffEditor.unchangedRegionBackground':'#EFF0FA','diffEditor.unchangedRegionForeground':'#4F5674',
  }});
  const apply = () => api.editor.setTheme(document.documentElement.dataset.aiDlcTheme === 'dark' ? 'aidlc-midnight' : 'aidlc-light');
  new MutationObserver(apply).observe(document.documentElement, {attributes:true, attributeFilter:['data-ai-dlc-theme']});
  apply();
  return api;
}

function monaco() {
  if (loading) return loading;
  const base = new URL('vendor/monaco/vs/', document.baseURI);
  loading = new Promise((resolve, reject) => {
    if (globalThis.monaco?.editor) { resolve(globalThis.monaco); return; }
    const script = document.createElement('script');
    script.src = new URL('loader.js', base).href;
    script.onload = () => {
      try {
        globalThis.require.config({paths:{vs:base.href.slice(0,-1)}});
        globalThis.require(['vs/editor/editor.main'], () => resolve(globalThis.monaco), reject);
      } catch (error) { reject(error); }
    };
    script.onerror = reject;
    document.head.append(script);
  }).then(registerThemes);
  return loading;
}

const options = {
  automaticLayout:true, minimap:{enabled:false}, scrollBeyondLastLine:false,
  fontSize:13, lineHeight:21, padding:{top:11,bottom:11},
  fontFamily:'Cascadia Code, Consolas, ui-monospace, monospace', renderLineHighlight:'gutter',
};

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content != null) node.textContent = content;
  return node;
}

function button(label, handler, title) {
  const node = element('button', 'code-review-button', label);
  node.type = 'button';
  if (title) node.title = title;
  node.addEventListener('click', handler);
  return node;
}

class CodeEditor extends HTMLElement {
  connectedCallback() {
    const version = this.version = (this.version || 0) + 1;
    if (Object.hasOwn(this, 'value')) {
      const value = this.value;
      delete this.value;
      this.value = value;
    }
    const textarea = this.textarea = element('textarea','code-edit-fallback');
    textarea.value = this.value;
    textarea.spellcheck = false;
    textarea.setAttribute('aria-label','Edit source file');
    textarea.addEventListener('input', () => this.changed(textarea.value));
    this.replaceChildren(textarea);
    monaco().then(api => {
      if (!this.isConnected || version !== this.version) return;
      const host = element('div','code-edit-surface');
      this.append(host);
      this.editor = api.editor.create(host,{...options, value:this.value,
        language:language(this.getAttribute('filename') || ''), ariaLabel:'Edit proposed source'});
      textarea.remove();
      this.textarea = null;
      this.editor.onDidChangeModelContent(() => this.changed(this.editor.getValue()));
    }).catch(() => {});
  }

  changed(value) {
    this.text = value;
    this.dispatchEvent(new CustomEvent('valueChange',{detail:value,bubbles:true}));
  }

  set value(value) {
    this.text = value ?? '';
    if (this.textarea && this.textarea.value !== this.text) this.textarea.value = this.text;
    if (this.editor && this.editor.getValue() !== this.text) this.editor.setValue(this.text);
  }
  get value() { return this.text ?? ''; }

  disconnectedCallback() {
    ++this.version;
    const model = this.editor?.getModel();
    this.editor?.dispose();
    model?.dispose();
    this.editor = this.textarea = null;
    this.replaceChildren();
  }
}

class DiffEditor extends HTMLElement {
  connectedCallback() {
    if (Object.hasOwn(this, 'comparison')) {
      const comparison = this.comparison;
      delete this.comparison;
      this.comparison = comparison;
    } else this.render();
  }

  set comparison(value) {
    if (this.data === value) return;
    this.data = value;
    if (this.isConnected) this.render();
  }
  get comparison() { return this.data; }

  render() {
    this.dispose();
    if (!this.data?.models) return;
    const version = this.version;
    monaco().then(api => {
      if (!this.isConnected || version !== this.version) return;
      this.create(api);
      this.dispatchEvent(new CustomEvent('monaco-ready',{detail:true}));
    }).catch(() => {
      if (version === this.version) this.dispose();
    });
  }

  create(api) {
    const frame = this.frame = element('section','code-review-frame');
    const toolbar = element('header','code-review-toolbar');
    const modes = element('div','code-review-modes');
    modes.setAttribute('role','group');
    modes.setAttribute('aria-label','Code view');
    const tools = element('div','code-review-actions');
    this.status = element('span','code-review-counter','Finding changes…');
    this.status.setAttribute('role','status');
    this.previous = button('‹', () => this.change(-1), 'Previous change');
    this.next = button('›', () => this.change(1), 'Next change');
    this.previous.setAttribute('aria-label','Previous change');
    this.next.setAttribute('aria-label','Next change');
    this.previous.disabled = this.next.disabled = true;
    const surface = element('div','code-review-surface');
    const diffHost = element('div','code-review-editor');
    const fullHost = element('div','code-review-editor');
    fullHost.hidden = true;
    surface.append(diffHost, fullHost);
    const label = this.label = element('div','code-review-path',this.data.path);
    label.title = this.data.path;
    label.prepend(element('span','code-file-marker','FILE'));
    this.mode = 'unified';
    this.fullSource = 'proposed';
    const source = element('select','code-review-button code-source-select');
    source.hidden = true;
    source.setAttribute('aria-label','Full-file revision');
    for (const [value, title] of [['proposed','Proposed'],['original','Original']]) {
      const option = element('option',null,title);
      option.value = value;
      source.append(option);
    }
    source.addEventListener('change', () => {
      this.fullSource = source.value;
      this.fullEditor?.setModel(this.models[this.fullSource === 'original' ? 0 : 1]);
    });
    this.hideUnchanged = true;
    const collapse = button('Expand unchanged', () => {
      this.hideUnchanged = !this.hideUnchanged;
      this.editor.updateOptions({hideUnchangedRegions:{enabled:this.hideUnchanged}});
      collapse.textContent = this.hideUnchanged ? 'Expand unchanged' : 'Collapse unchanged';
    });
    const setMode = mode => {
      this.mode = mode;
      for (const [key, control] of controls) control.setAttribute('aria-pressed', String(key === mode));
      collapse.disabled = mode === 'file';
      source.hidden = mode !== 'file';
      diffHost.hidden = mode === 'file';
      fullHost.hidden = mode !== 'file';
      if (mode === 'file') {
        this.fullEditor ??= api.editor.create(fullHost,{...options,model:this.models[1],readOnly:true,ariaLabel:'Proposed file'});
        this.fullEditor.layout();
      } else {
        this.editor.updateOptions({renderSideBySide:mode === 'split'});
        this.editor.layout();
      }
    };
    const controls = [['unified','Unified'],['split','Side by side'],['file','Full file']].map(([mode, text]) => {
      const control = button(text, () => setMode(mode));
      control.setAttribute('aria-pressed',String(mode === 'unified'));
      modes.append(control);
      return [mode, control];
    });
    const dialog = this.dialog = element('dialog','code-review-dialog');
    const inline = this.inline = element('div','code-review-inline');
    dialog.setAttribute('aria-label','Floating code review');
    const float = button('Float', () => {
      if (dialog.open) { dialog.close(); return; }
      dialog.append(frame);
      dialog.showModal();
      float.textContent = 'Dock';
    });
    const fullscreen = button('Fullscreen', async () => {
      if (document.fullscreenElement === frame) await document.exitFullscreen();
      else if (frame.requestFullscreen) {
        try { await frame.requestFullscreen(); }
        catch { if (!dialog.open) float.click(); }
      } else if (!dialog.open) float.click();
    });
    this.fullscreenChanged = () => { fullscreen.textContent = document.fullscreenElement === frame ? 'Exit fullscreen' : 'Fullscreen'; };
    document.addEventListener('fullscreenchange', this.fullscreenChanged);
    dialog.addEventListener('close', () => {
      inline.append(frame);
      float.textContent = 'Float';
      float.focus();
    });
    tools.append(this.previous,this.status,this.next,source,collapse,float,fullscreen);
    toolbar.append(modes,tools);
    frame.append(label,toolbar,surface);
    inline.append(frame);
    this.replaceChildren(inline,dialog);
    const {original,modified} = this.data.models;
    const syntax = language(this.data.path);
    this.models = [api.editor.createModel(original,syntax),api.editor.createModel(modified,syntax)];
    this.editor = api.editor.createDiffEditor(diffHost,{
      ...options, readOnly:true, originalEditable:false, renderSideBySide:false, useInlineViewWhenSpaceIsLimited:true,
      ignoreTrimWhitespace:false, hideUnchangedRegions:{enabled:true,contextLineCount:3,minimumLineCount:6},
      originalAriaLabel:'Original source', modifiedAriaLabel:'Proposed source',
    });
    this.index = -1;
    this.editor.onDidUpdateDiff(() => {
      const length = this.editor.getLineChanges()?.length || 0;
      if (length && this.index < 0) this.change(1);
      else this.updateCounter(length);
    });
    this.editor.setModel({original:this.models[0],modified:this.models[1]});
  }

  updateCounter(count) {
    this.previous.disabled = this.next.disabled = !count;
    this.status.textContent = count ? `${this.index + 1} / ${count}` : 'No text changes';
    this.status.setAttribute('aria-label',count ? `Change ${this.index + 1} of ${count}` : 'No text changes');
  }

  change(direction) {
    const changes = this.editor?.getLineChanges() || [];
    if (!changes.length) return;
    this.index = (this.index + direction + changes.length) % changes.length;
    const current = changes[this.index];
    const line = Math.max(1, this.mode === 'file' && this.fullSource === 'original'
      ? current.originalStartLineNumber : current.modifiedStartLineNumber);
    const track = this.mode === 'file' ? this.fullEditor : this.editor.getModifiedEditor();
    track.setPosition({lineNumber:line,column:1});
    track.revealLineInCenter(line);
    if (this.mode === 'split') this.editor.getOriginalEditor().revealLineInCenter(Math.max(1,current.originalStartLineNumber));
    this.updateCounter(changes.length);
  }

  dispose() {
    this.version = (this.version || 0) + 1;
    if (this.fullscreenChanged) document.removeEventListener('fullscreenchange',this.fullscreenChanged);
    if (this.frame && document.fullscreenElement === this.frame) void document.exitFullscreen().catch(() => {});
    this.fullEditor?.dispose();
    this.editor?.dispose();
    for (const model of this.models || []) model.dispose();
    this.fullEditor = this.editor = this.frame = null;
    this.models = [];
    this.replaceChildren();
    this.dispatchEvent(new CustomEvent('monaco-ready',{detail:false}));
  }

  disconnectedCallback() { this.dispose(); }
}

if (!customElements.get('aidlc-code-editor')) customElements.define('aidlc-code-editor',CodeEditor);
if (!customElements.get('aidlc-diff-editor')) customElements.define('aidlc-diff-editor',DiffEditor);
