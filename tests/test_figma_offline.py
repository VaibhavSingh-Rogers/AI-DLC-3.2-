import base64
import io
import json
import pytest
from PIL import Image
from app.integrations.figma_offline import import_snapshot, get_snapshot, _CACHE
from app.integrations.figma_client import FigmaError, prompt_context
from app.schemas.models import WorkflowRequest


def file(name, content):
    if isinstance(content,str): content=content.encode()
    return {'name':name,'content':base64.b64encode(content).decode()}


def png():
    out=io.BytesIO(); Image.new('RGB',(20,30),'white').save(out,format='PNG'); return out.getvalue()


def test_combined_import_and_prompt():
    inputs=[file('login.css','/* Login */\n.login { color: red; }'), file('login.svg','<svg xmlns="http://www.w3.org/2000/svg" width="900"><g><text>Welcome</text><rect width="30" height="40"/></g></svg>'),file('login.png',png()),file('account.css','.account { padding: 8px; }')]
    snapshot=import_snapshot(inputs)
    assert snapshot['source']=='offline' and len(snapshot['frames'])==2
    assert get_snapshot(snapshot['snapshot_id'])==snapshot
    assert import_snapshot(list(reversed(inputs)))['snapshot_id']==snapshot['snapshot_id']
    assert len(snapshot['previews'])==1 and snapshot['previews'][0]['url'].startswith('data:image/png;base64,')
    prompt=prompt_context({'figma_context':snapshot})
    assert 'Welcome' in prompt and 'color: red' in prompt and 'padding: 8px' in prompt
    assert 'base64' not in prompt
    assert 'offline' in prompt


def test_figma_css_declarations_without_selector():
    css='/* Search tool */\nwidth: 320px;\nbackground: #FFFFFF;\nborder-radius: 8px;'
    snapshot=import_snapshot([file('Search-tool.css',css),file('Search-tool.png',png())])
    assert snapshot['frames'][0]['design']['css_reference']==css
    assert 'width: 320px' in prompt_context({'figma_context':snapshot})


def test_svg_no_active_content():
    snap=import_snapshot([file('a.svg','<svg><script>badscript()</script><image href="https://example.invalid/private"/><rect onclick="badclick()" width="10"/></svg>')])
    data=json.dumps(snap['frames'])
    for value in ['badscript','badclick','example.invalid']: assert value not in data
    assert 'asset_reference_omitted' in data


def test_json_selected_frame():
    node={'type':'FRAME','id':'1:2','name':'Login','children':[{'type':'TEXT','characters':'Welcome'},{'type':'TEXT','visible':False,'characters':'Secret'}]}
    snap=import_snapshot([file('a.json',json.dumps({'nodes':{'1:2':{'document':node}}}))])
    assert 'Welcome' in json.dumps(snap['frames']) and 'Secret' not in json.dumps(snap['frames'])


@pytest.mark.parametrize('files',[
    [file('a.png',png())], [file('a.css','')], [file('a.svg','<svg>')],
    [file('a.css','not css')], [file('a.css','color: ;')],
    [file('a.svg','<!DOCTYPE svg [<!ENTITY x "bad">]><svg>&x;</svg>')],
    [file('a.json','{"document":{"type":"DOCUMENT"}}')],
    [file('a.json','{"nodes":{"a":{},"b":{}}}')],
    [file('a.css','.x{}'),file('a.CSS','.y{}')], [file('../a.css','.x{}')],
    [file('a.css','.x{}'),file('a.png','not a png')],
    [file('a.css','.x{'+ 'x'*510000+'}')],
    [file(f'{i}.css','.x{}') for i in range(9)],
    [file('a.txt','text')],
])
def test_invalid_imports(files):
    with pytest.raises(FigmaError): import_snapshot(files)


def test_expired_snapshot():
    snap=import_snapshot([file('a.css','.a {color:blue}')]); _CACHE[snap['snapshot_id']]=(0,snap)
    with pytest.raises(FigmaError,match='expired'): get_snapshot(snap['snapshot_id'])


def test_request_backward_compatible():
    common={'jira_key':'RET-39','repository':'org/repo'}
    assert WorkflowRequest(**common).figma_source=='rest'
    assert WorkflowRequest(**common,figma_source='offline',figma_snapshot_id='a'*64).figma_urls==[]
