import asyncio, subprocess, json, base64
from pathlib import Path
from types import SimpleNamespace
import httpx
from app.review import manifest, digest, file_diff
from app.integrations.figma_client import design_prompt_payload
from app.integrations.figma_offline import import_snapshot
from app.context_intelligence.collector import rag_context
from app.stacks import stacks


def git(root,*args):
    return subprocess.check_output(['git',*args],cwd=root,text=True).strip()


def test_large_review_and_edit_detection(tmp_path):
    git(tmp_path,'init','-q'); git(tmp_path,'config','user.name','Test');git(tmp_path,'config','user.email','test@example.invalid')
    (tmp_path/'base.txt').write_text('base');git(tmp_path,'add','.');git(tmp_path,'commit','-qm','base')
    base=git(tmp_path,'rev-parse','HEAD')
    path=tmp_path/'big.ts';path.write_text('export const x = 1;\n'*40000)
    for i in range(160): (tmp_path/f'f{i}.txt').write_text('sample')
    async def check():
        rows=await manifest(tmp_path,base);assert len(rows)==161 and not any(x['blocked'] for x in rows)
        row=next(r for r in rows if r['path']=='big.ts');page=await file_diff(tmp_path,base,row)
        assert page['next_offset']==120000 and page['total']>400000
        next_page=await file_diff(tmp_path,base,row,page['next_offset']);assert next_page['offset']==120000
        before=await digest(tmp_path);path.write_text('edited');assert await digest(tmp_path)!=before
        (tmp_path/'.env').write_text('secret');assert any(r['blocked'] for r in await manifest(tmp_path,base))
    asyncio.run(check())


def test_large_figma_selected_screen():
    text='.screen { color:red; }\n'*4000
    snapshot=import_snapshot([{'name':'screen.css','content':base64.b64encode(text.encode()).decode()}])
    assert snapshot['context_chars']>48000 and 'color:red' in design_prompt_payload(snapshot)


def test_rag_contract_and_citations():
    def handler(req):
        assert req.url.path=='/api/v1/chat' and json.loads(req.content)['top_k']==5
        return httpx.Response(200,json={'answer':'Design rule','citations':[{'source':'doc','file_path':'rules.pdf','score':0.7}],'token_usage':{'total_tokens':42}})
    settings=SimpleNamespace(mock_mode=False,rag_service_url='https://rag.example.invalid',rag_service_token='',rag_timeout_seconds=5)
    state={'rag_enabled':True,'requirements':{'summary':'story'},'repository':'org/repo','jira_key':'A-1','run_id':'r1'}
    result=asyncio.run(rag_context(settings,state,httpx.MockTransport(handler)))
    assert result['status']=='ready' and result['items'][0]['citations'][0]['file_path']=='rules.pdf'


def test_java_profiles(tmp_path):
    (tmp_path/'build.gradle.kts').write_text('plugins { java }')
    assert stacks.detect(tmp_path).name=='java'
    assert stacks.detect(tmp_path).checks(str(tmp_path))==[['gradle','build','--build-cache']]


def test_cache_fetches_updated_branch_without_cross_workflow_writes(tmp_path):
    from app.integrations.github_client import GitHubClient
    remote=tmp_path/'origin.git'; remote.mkdir(); git(remote,'init','--bare','-q')
    src=tmp_path/'src';src.mkdir();git(src,'init','-q','-b','main');git(src,'config','user.name','Test');git(src,'config','user.email','test@example.invalid');(src/'a.txt').write_text('one');git(src,'add','.');git(src,'commit','-qm','one');git(src,'remote','add','origin',str(remote));git(src,'push','-q','origin','main')
    cache_root=tmp_path/'cache';cache_root.mkdir()
    client=GitHubClient('','https://api.github.com');real=client._git;calls=[]
    async def intercepted(args,where,authenticated=False):
        args=[str(remote) if str(x).startswith('https://github.com/') else x for x in args];calls.append(args)
        return await real(args,where,False)
    client._git=intercepted
    async def scenario():
        one=cache_root/'run1'/'demo';one.parent.mkdir();await client._clone_for_run('RogersCommunications/demo',cache_root,one,'main');assert (one/'a.txt').read_text()=='one';(one/'a.txt').write_text('local edit')
        (src/'a.txt').write_text('two');git(src,'add','.');git(src,'commit','-qm','two');git(src,'push','-q','origin','main')
        two=cache_root/'run2'/'demo';two.parent.mkdir();await client._clone_for_run('RogersCommunications/demo',cache_root,two,'main');assert (two/'a.txt').read_text()=='two';assert (one/'a.txt').read_text()=='local edit'
        assert sum(1 for call in calls if call[0]=='init')==1
    asyncio.run(scenario())
