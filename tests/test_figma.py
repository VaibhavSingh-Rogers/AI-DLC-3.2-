import asyncio
import json
import httpx
import pytest
from app.integrations.figma_client import FigmaClient, FigmaError, parse_frame_url, prompt_context, _CACHE

URL = 'https://www.figma.com/design/SharedFile/App?node-id=12-34'
URL2 = 'https://www.figma.com/design/SharedFile/App?node-id=12-35'

@pytest.fixture(autouse=True)
def clear_cache():
    _CACHE.clear()
    yield
    _CACHE.clear()

@pytest.mark.parametrize('url', [
    'https://www.figma.com/design/SharedFile/App',
    'https://www.figma.com/design/SharedFile/App?node-id=0-1&node-id=12-34',
    'https://figma.com.evil.test/design/SharedFile/App?node-id=12-34',
    'https://www.figma.com@evil.test/design/SharedFile/App?node-id=12-34',
    'http://www.figma.com/design/SharedFile/App?node-id=12-34',
    'https://www.figma.com/design/SharedFile/App?node-id=12-34,12-35',
])
def test_reject_bad_or_whole_file_url(url):
    with pytest.raises(FigmaError): parse_frame_url(url)


def test_parse_frame_url():
    assert parse_frame_url(URL) == ('SharedFile','12:34')
    assert parse_frame_url('https://figma.com/file/ABC/Design?node-id=12%3A34') == ('ABC','12:34')


def test_exact_selected_nodes_batch_cache_and_prompt():
    requests = []
    def handler(request):
        requests.append(request)
        assert request.headers['X-Figma-Token'] == 'secret-test-token'
        assert request.url.host == 'api.figma.com'
        assert request.url.params['ids'] == '12:34,12:35'
        if '/nodes' in request.url.path:
            return httpx.Response(200,json={'version':'42','nodes':{
                '12:34':{'document':{'id':'12:34','name':'Our login','type':'FRAME','absoluteBoundingBox':{'x':100,'y':200,'width':300,'height':400},'children':[
                    {'id':'20:1','type':'TEXT','characters':'Welcome','absoluteBoundingBox':{'x':110,'y':220,'width':50,'height':30}},
                    {'id':'20:2','type':'TEXT','characters':'Hidden content','visible':False}]},'components':{'secret':'unrelated component metadata'}},
                '12:35':{'document':{'id':'12:35','name':'Our account','type':'FRAME'}},
                '99:99':{'document':{'id':'99:99','name':'OTHER APPLICATION','type':'FRAME'}}}})
        assert request.url.params['version'] == '42'
        return httpx.Response(200,json={'images':{'12:34':'https://images.example/a.png','12:35':'https://images.example/b.png','99:99':'https://images.example/unrelated.png'}})
    async def run():
        client=FigmaClient('secret-test-token',transport=httpx.MockTransport(handler))
        snapshot=await client.retrieve([URL,URL2,URL])
        again=await client.retrieve([URL,URL2])
        assert snapshot == again
        assert len(requests)==2
        assert [x['node_id'] for x in snapshot['frames']]==['12:34','12:35']
        assert snapshot['frames'][0]['design']['children'][0]['bounds']['x']==10
        assert len(snapshot['previews'])==2
        text=prompt_context({'figma_context':snapshot})
        assert 'Our login' in text and 'Our account' in text and 'Welcome' in text
        for excluded in ('OTHER APPLICATION','Hidden content','unrelated component metadata','secret-test-token','images.example'):
            assert excluded not in text
            if excluded != 'images.example': assert excluded not in json.dumps(snapshot)
        assert prompt_context({}) == ''
    asyncio.run(run())

@pytest.mark.parametrize('node', [None, {'id':'12:34','type':'CANVAS'}, {'id':'12:34','type':'SECTION'}, {'id':'99:99','type':'FRAME'}])
def test_invalid_node_fails_closed(node):
    async def run():
        client=FigmaClient('token',transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'nodes':{'12:34':{'document':node}}})))
        with pytest.raises(FigmaError): await client.retrieve([URL])
    asyncio.run(run())

@pytest.mark.parametrize('status', [403,404,429,500])
def test_api_errors(status):
    async def run():
        client=FigmaClient('token',transport=httpx.MockTransport(lambda r:httpx.Response(status,headers={'Retry-After':'60'})))
        with pytest.raises(FigmaError) as e: await client.retrieve([URL])
        assert e.value.status_code == (502 if status==500 else status)
    asyncio.run(run())


def test_mock_and_no_token():
    async def run():
        with pytest.raises(FigmaError): await FigmaClient().retrieve([URL])
        snapshot=await FigmaClient(mock=True).retrieve([URL])
        assert snapshot['mock'] and snapshot['frames'][0]['node_id']=='12:34'
        assert len(snapshot['snapshot_id'])==64
        assert snapshot['previews']==[]
    asyncio.run(run())


def test_oversize_context_not_silently_truncated():
    async def run():
        def handler(r):
            if '/nodes' in r.url.path:
                return httpx.Response(200,json={'nodes':{'12:34':{'document':{'id':'12:34','type':'FRAME','children':[{'type':'TEXT','characters':'x'*510000}]}}}})
            return httpx.Response(200,json={'images':{}})
        with pytest.raises(FigmaError,match='exceeds'):
            await FigmaClient('token',transport=httpx.MockTransport(handler)).retrieve([URL])
    asyncio.run(run())


def test_preview_failure_does_not_fabricate_image():
    async def run():
        def handler(r):
            if '/nodes' in r.url.path:
                return httpx.Response(200,json={'nodes':{'12:34':{'document':{'id':'12:34','type':'FRAME'}}}})
            return httpx.Response(429)
        snapshot=await FigmaClient('token',transport=httpx.MockTransport(handler)).retrieve([URL])
        assert snapshot['warnings'] and not snapshot['previews']
    asyncio.run(run())
