"""Offline design imports: selected exports only; never execute or fetch uploaded content."""
import base64
import binascii
import hashlib
import io
import json
import re
import time
from threading import Lock
from collections import OrderedDict
from pathlib import PurePath
from xml.etree import ElementTree as ET

from PIL import Image
from app.integrations.figma_client import FigmaError, MAX_FRAMES, MAX_CONTEXT_CHARS, compact_node, _ROOT_TYPES

MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 24 * 1024 * 1024
MAX_FILES = MAX_FRAMES * 4
_CACHE = OrderedDict()
_CACHE_LOCK = Lock()


def fail(message):
    raise FigmaError(message)


def svg_context(raw):
    # No DTD/entity expansion, external resource resolution or SVG rendering.
    if re.search(r'<!\s*(DOCTYPE|ENTITY)', raw, re.I):
        fail('SVG document types and entities are not supported.')
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        fail('Invalid SVG. Copy as SVG in Figma and save the complete text.')
    def tag(e): return e.tag.rsplit('}', 1)[-1]
    if tag(root) != 'svg': fail('Expected an SVG root element.')
    tags = {'svg','g','rect','circle','ellipse','line','polyline','polygon','path','text','tspan','image','use','defs','clipPath','mask','linearGradient','radialGradient','stop','symbol'}
    attrs = {'id','x','y','x1','y1','x2','y2','cx','cy','r','rx','ry','width','height','viewBox','transform','fill','fill-opacity','fill-rule','stroke','stroke-width','stroke-opacity','opacity','font-family','font-size','font-weight','text-anchor','letter-spacing','style','offset','stop-color','stop-opacity','points','d','clip-path','mask'}
    count = 0
    def visit(e, depth=0):
        nonlocal count
        count += 1
        if depth > 50 or count > 8000: fail('SVG exceeds 8,000 elements or 50 levels; select a smaller frame.')
        name = tag(e)
        if name not in tags: return None
        out = {'tag':name}
        for k,v in e.attrib.items():
            if k not in attrs: continue
            if k in ('d','points') and len(v)>300: out[k+'_omitted'] = True; continue
            if len(v)>1000: fail('SVG attribute too large; export a simpler frame.')
            out[k]=v
        if name in ('text','tspan') and e.text: out['text']=e.text
        if name in ('image','use'): out['asset_reference_omitted']=True
        children = [x for child in e if (x:=visit(child,depth+1)) is not None]
        if children: out['children']=children
        return out
    return visit(root)


def json_context(raw):
    try: data=json.loads(raw)
    except (ValueError, RecursionError): fail('Invalid design JSON.')
    if not isinstance(data,dict): fail('Expected a selected-frame JSON object.')
    # Accept one REST-compatible node export per file; reject full-file or multi-node dumps.
    if 'nodes' in data:
        nodes=data['nodes']
        if not isinstance(nodes,dict) or len(nodes)!=1: fail('JSON must contain exactly one selected frame per file.')
        data=next(iter(nodes.values()))
    if isinstance(data,dict) and 'document' in data: data=data['document']
    if not isinstance(data,dict) or data.get('type') not in _ROOT_TYPES or not data.get('visible',True): fail('JSON must contain a visible frame/component/group, not a whole file.')
    try: return compact_node(data,data.get('absoluteBoundingBox') or {},[0])
    except (TypeError, AttributeError, ValueError, RecursionError): fail('Invalid selected-frame JSON structure.')


def png_preview(raw):
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format != 'PNG' or im.width*im.height > 12_000_000: fail('PNG must be valid and at most 12 megapixels.')
            im.verify()
        # Re-encode to strip metadata and never serve arbitrary uploaded bytes.
        with Image.open(io.BytesIO(raw)) as im:
            im.thumbnail((1000,1000))
            out=io.BytesIO(); im.convert('RGBA').save(out,format='PNG')
        if out.tell()>MAX_FILE: fail('PNG preview too large; use a smaller screenshot.')
        return 'data:image/png;base64,'+base64.b64encode(out.getvalue()).decode('ascii')
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError): fail('Invalid or oversized PNG screenshot.')


def import_snapshot(files):
    if not 1<=len(files)<=MAX_FILES: fail('Select up to 8 screens (CSS, SVG, JSON and optional PNG for each).')
    groups={}; total=0; digest=hashlib.sha256(); warnings=[]
    for item in sorted(files,key=lambda x:x['name'].lower()):
        name=item['name']; path=PurePath(name)
        if '/' in name or '\\' in name or len(name)>160 or not re.fullmatch(r'[\w .()-]+\.(css|svg|json|png)',name,re.I): fail('Use simple screen filenames ending in .css, .svg, .json or .png.')
        ext=path.suffix.lower(); stem=path.stem.lower()
        try: raw=base64.b64decode(item['content'],validate=True)
        except (ValueError,binascii.Error): fail('Invalid encoded file.')
        total+=len(raw)
        if not raw or len(raw)>MAX_FILE or total>MAX_TOTAL: fail('Import limit: 8 MiB per file, 24 MiB total; no empty files.')
        group=groups.setdefault(stem,{'name':path.stem,'files':{}})
        if ext in group['files']: fail('Duplicate export for '+path.stem+ext)
        group['files'][ext]=raw
        digest.update(json.dumps([name,hashlib.sha256(raw).hexdigest()]).encode())
    if len(groups)>MAX_FRAMES: fail('Select no more than 8 screens.')
    frames=[]; previews=[]
    for stem,group in groups.items():
        files=group['files']; name=group['name']; design={'name':name,'type':'OFFLINE_FRAME'}
        if not any(k in files for k in ('.css','.svg','.json')): fail('PNG is a human preview only. Add matching CSS, SVG or JSON for '+name+'.')
        for ext,raw in files.items():
            if ext=='.png':
                previews.append({'file_key':'offline','node_id':stem,'url':png_preview(raw)}); continue
            try: text=raw.decode('utf-8-sig')
            except UnicodeError: fail('Save CSS, SVG and JSON as UTF-8 text.')
            if ext=='.css':
                if not text.strip() or not (('{' in text and '}' in text) or re.search(r'(?m)^\s*[-_a-zA-Z][-_a-zA-Z0-9]*\s*:\s*[^;\s{}][^;{}]*(?:;|$)',text)): fail('CSS export appears empty or invalid for '+name+'.')
                # CSS is inert model reference, never injected into the UI or repository.
                design['css_reference']=text.strip()
            elif ext=='.svg': design['svg_geometry']=svg_context(text)
            else: design['json_design']=json_context(text)
        frames.append({'file_key':'offline','node_id':stem,'version':None,'design':design})
    if any('svg_geometry' in f['design'] for f in frames): warnings.append('SVG geometry is filtered; long paths, image assets and unsupported elements are omitted. No SVG is rendered or fetched.')
    warnings.append('Offline exports are user-selected, not verified against Figma. PNG is for human review only; CSS/SVG/JSON drive the model. Keep all exports for one screen under the same filename stem.')
    encoded=json.dumps(frames,ensure_ascii=False,separators=(',',':'))
    if len(encoded)>MAX_CONTEXT_CHARS: fail('Offline context exceeds 500,000 characters. Split selected screens into smaller groups.')
    if len(encoded)>160000: warnings.append('Large design: Copilot receives bounded per-screen excerpts; full compact snapshot retained.')
    snapshot={'source':'offline','frames':frames,'previews':previews,'warnings':warnings,'mock':False,'context_chars':len(encoded),'snapshot_id':digest.hexdigest()}
    with _CACHE_LOCK:
        _CACHE[snapshot['snapshot_id']]=(time.monotonic()+1800,snapshot)
        _CACHE.move_to_end(snapshot['snapshot_id'])
        while len(_CACHE)>8: _CACHE.popitem(last=False)
    return snapshot


def get_snapshot(snapshot_id):
    with _CACHE_LOCK:
        entry=_CACHE.get(snapshot_id)
    if not entry or entry[0]<=time.monotonic(): fail('Offline preview expired or backend restarted. Import and preview again.')
    return entry[1]
