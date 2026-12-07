"""Read-only context orchestration. RagOnDocs remains an externally owned service."""
import asyncio
import json
import re
import time
from hashlib import sha256
from urllib.parse import urlsplit, quote, unquote
from html.parser import HTMLParser
from datetime import datetime, timezone
import httpx


async def rag_context(settings, state, transport=None):
    if not state.get('rag_enabled'): return {'source':'RagOnDocs','status':'disabled','items':[]}
    if settings.mock_mode: return {'source':'RagOnDocs','status':'mock','items':[],'warning':'No live RAG request was made'}
    url=settings.rag_service_url.rstrip('/')
    if not url: return {'source':'RagOnDocs','status':'unconfigured','items':[],'warning':'Set RAG_SERVICE_URL in backend .env'}
    p=urlsplit(url)
    if p.scheme!='https' and not (p.scheme=='http' and p.hostname in ('localhost','127.0.0.1','::1')):
        return {'source':'RagOnDocs','status':'failed','items':[],'warning':'Use approved HTTPS service or localhost'}
    if p.username or p.password or p.query or p.fragment: return {'source':'RagOnDocs','status':'failed','items':[],'warning':'Invalid service URL'}
    headers={'Authorization':'Bearer '+settings.rag_service_token} if settings.rag_service_token else {}
    story=state['requirements']; query=f"Find business rules, design contracts, dependencies and testing guidance for {state['repository']} / {state['jira_key']}: {story.get('summary','')}\n{story.get('description','')[:14000]}"
    start=time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=settings.rag_timeout_seconds,follow_redirects=False,transport=transport) as client:
            response=await client.post(url+'/api/v1/chat',headers=headers,json={'session_id':'aidlc-'+state['run_id'],'query':query,'top_k':5})
            response.raise_for_status(); data=response.json()
        if not isinstance(data.get('answer'),str): raise ValueError('Invalid response')
        citations=[{k:c.get(k) for k in ('source','file_path','breadcrumb','section_header','page_number','score')} for c in data.get('citations',[])[:50] if isinstance(c,dict)]
        return {'source':'RagOnDocs','status':'ready','items':[{'id':'RAG-1','title':'RAG synthesized answer','text':data['answer'][:24000],'truncated':len(data['answer'])>24000,'citations':citations}], 'effective_query':data.get('effective_query'),'latency_ms':data.get('latency_ms'),'elapsed_ms':round((time.monotonic()-start)*1000),'token_usage':data.get('token_usage'),'retrieval_stats':data.get('retrieval_stats')}
    except (httpx.HTTPError,ValueError,TypeError,AttributeError):
        return {'source':'RagOnDocs','status':'failed','items':[],'warning':'RAG request failed. Review service configuration and approve proceeding without it.'}


async def jira_context(jira,state):
    story=state['requirements']; key=state['jira_key']
    items=[{'id':'JIRA-1','title':story.get('summary',key),'text':story.get('description',''),'updated':story.get('updated'),'url':getattr(jira,'base_url','').rstrip('/')+'/browse/'+key if getattr(jira,'base_url','') else None}]
    criteria = "\n".join(str(item) for item in story.get("acceptance_criteria", []))
    if criteria:
        items.append({"id": "JIRA-AC", "title": "Acceptance criteria", "text": criteria, "url": items[0]["url"]})
    if getattr(jira,'mock',False) or not hasattr(jira,'_request'):
        return {'source':'Jira','status':'mock' if getattr(jira,'mock',False) else 'ready','items':items}
    try:
        from app.jira_tickets import description_text
        start=0
        while start<200:
            data=await jira._request('GET',f'issue/{quote(key,safe="")}/comment',params={'startAt':start,'maxResults':50})
            comments=data.get('comments',[])
            for comment in comments:
                items.append({'id':'JIRA-C'+str(comment.get('id',len(items))),'title':'Jira comment','text':description_text(comment.get('body'))[:12000],'url':getattr(jira,'base_url','').rstrip('/')+'/browse/'+key+'?focusedCommentId='+str(comment.get('id','')),'updated':comment.get('updated')})
            start+=len(comments)
            if not comments or start>=data.get('total', float('inf')) or len(comments)<50: break
        return {'source':'Jira','status':'ready','items':items,'warning':'Comment collection limited to 200' if start>=200 else None}
    except (RuntimeError, httpx.HTTPError, ValueError, TypeError):
        return {'source':'Jira','status':'partial','items':items,'warning':'Jira comments could not all be retrieved'}


class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "li", "br", "tr", "pre", "h1", "h2", "h3"}:
            self.parts.append("\n")
        href = dict(attrs).get("href") if tag == "a" else None
        if href and href.startswith("https://"):
            self.parts.append(f" ({href}) ")

    def handle_data(self, data):
        self.parts.append(data)


def links_in(items):
    return list(dict.fromkeys(
        raw.rstrip(".,);:'") for item in items
        for raw in re.findall(r'https://[^\s<>"\]]+', item.get("text") or "")
    ))


def evidence_source(name, items, *, absent="not_applicable"):
    count = sum(item.get("status") == "ready" for item in items)
    status = absent if not items else "ready" if count == len(items) else "partial" if count else "unavailable"
    return {"source": name, "status": status, "items": items}


async def linked_context(state, jira_source, *, github=None, mock=False):
    from app.github_references import EvidenceResolver, extract_github
    sources = jira_source["items"]
    urls = links_in(sources)
    github_links = extract_github("\n".join(item.get("text") or "" for item in sources),
                                  getattr(github, "organization", None))
    if mock:
        return evidence_source("Confluence", [], absent="mock"), evidence_source("GitHub", [], absent="mock")
    if not urls and not github_links:
        return evidence_source("Confluence", []), evidence_source("GitHub", [])
    from app.v2.enterprise_sources import ConfluenceSource

    try:
        client = ConfluenceSource()
        origin = urlsplit(client.url)
    except (ValueError, ImportError):
        client, origin = None, None
    semaphore = asyncio.Semaphore(4)
    confluence = {}
    resolver = EvidenceResolver(github, state)
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as http:
        async def load_page(page, url):
            slug = page if isinstance(page, tuple) else None
            key = sha256("|".join(slug).encode()).hexdigest()[:10] if slug else page
            item = {"id": f"CONF-{key}", "title": slug[1] if slug else f"Confluence page {page}", "url": url}
            path = client.url + ("/wiki" if not origin.path.rstrip("/").endswith("/wiki") and
                                 origin.hostname.endswith(".atlassian.net") else "")
            try:
                async with semaphore:
                    endpoint = f"{path}/rest/api/content"
                    params = {"expand": "body.storage,version"}
                    if slug:
                        params.update({"spaceKey": slug[0], "title": slug[1], "type": "page", "limit": 2})
                    else:
                        endpoint += f"/{page}"
                    response = await http.get(endpoint, headers=client._headers(), params=params)
                    response.raise_for_status()
                    data = response.json()
                    if slug:
                        pages = data.get("results", [])
                        if len(pages) != 1:
                            return {**item, "status": "unavailable", "reason": "Confluence page title could not be resolved"}
                        data = pages[0]
                        item["id"] = f"CONF-{data['id']}"
                parser = PageText()
                parser.feed(data["body"]["storage"]["value"])
                text = "".join(parser.parts).strip()
                return {**item, "status": "ready", "title": data.get("title") or item["title"],
                        "text": text[:20000], "truncated": len(text) > 20000,
                        "version": (data.get("version") or {}).get("number")}
            except httpx.HTTPStatusError as error:
                return {**item, "status": "unavailable", "reason": f"Confluence HTTP {error.response.status_code}"}
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                return {**item, "status": "unavailable", "reason": "Confluence request or response unavailable"}

        for url in urls[:40]:
            try:
                parsed = urlsplit(url)
                if not parsed.hostname or parsed.username or parsed.password:
                    continue
                path_parts = parsed.path.strip("/").split("/")
                page = re.search(r"/pages/(\d+)(?:/|$)", parsed.path) or re.search(r"(?:^|&)pageId=(\d+)(?:&|$)", parsed.query)
                if origin and (parsed.scheme, parsed.hostname, parsed.port) == (origin.scheme, origin.hostname, origin.port):
                    title_link = re.search(r"/display/([A-Za-z0-9_~-]{1,64})/([^/]+)$", parsed.path)
                    if page:
                        confluence.setdefault(page.group(1), url)
                    elif title_link:
                        from urllib.parse import unquote_plus
                        title = unquote_plus(title_link.group(2))
                        if len(title) <= 240:
                            confluence.setdefault((title_link.group(1), title), url)
            except ValueError:
                continue
        page_tasks = [load_page(page, url) for page, url in list(confluence.items())[:8]]
        blob_tasks = [resolver.resolve(link) for link in github_links[:24]]
        rows = await asyncio.gather(*page_tasks, *blob_tasks)
    unique_pages = list({item["id"]: item for item in rows[:len(page_tasks)]}.values())
    conf = evidence_source("Confluence", unique_pages, absent="unconfigured" if not client else "not_applicable")
    git = evidence_source("GitHub", rows[len(page_tasks):])
    if len(confluence) > 8 or len(github_links) > 24 or len(urls) > 40:
        for source in (conf, git):
            source["warning"] = "Linked evidence was bounded. Open the Jira source to inspect remaining links."
    return conf, git


async def collect(settings,jira,state,github=None):
    started=time.monotonic()
    j,r=await asyncio.gather(jira_context(jira,state),rag_context(settings,state))
    c,g=await linked_context(state,j,github=github,mock=settings.mock_mode)
    f={'source':'Figma','status':'ready' if state.get('figma_context') else 'disabled','items':[{'id':'FIG-'+str(i+1),'title':row['design'].get('name',row['node_id']),'node_id':row['node_id'],'file_key':row['file_key']} for i,row in enumerate(state.get('figma_context',{}).get('frames',[]))]}
    sources=[j,c,g,f,r]
    # Preserve complete source manifest; budget text actually submitted to Copilot.
    remaining=64000; selected=[]; seen=set()
    for source in sources:
        source_budget = min(remaining, {"Jira":24000,"Confluence":14000,"GitHub":12000,"RagOnDocs":16000}.get(source["source"],16000))
        for item in source['items']:
            text=str(item.get('text','')); fingerprint=text.strip()
            if source['source']=='Figma': item['included']=True;continue
            if not fingerprint or fingerprint in seen or remaining<=0 or source_budget<=0: item['included']=False;continue
            seen.add(fingerprint); used=text[:min(remaining,source_budget,16000)]; remaining-=len(used); source_budget-=len(used)
            item['included']=True;item['prompt_chars']=len(used)
            origin = {key: item[key] for key in ("url", "repository", "branch", "revision", "path", "lines", "version")
                      if item.get(key) is not None}
            citations = item.get("citations", []) or ([{"source": source["source"], **origin}] if origin else [])
            selected.append({"id": item["id"], "source": source["source"], "title": item.get("title"),
                             "text": used, "citations": citations,
                             "excerpt": item.get("truncated", False) or len(used) < len(text)})
    return {'collected_at':datetime.now(timezone.utc).isoformat(),'sources':sources,'prompt_items':selected,'elapsed_ms':round((time.monotonic()-started)*1000),'prompt_chars':sum(len(x['text']) for x in selected)}


def prompt_context(state):
    package=state.get('context_package') or {}
    evidence = package.get("prompt_items", [])
    return ("\nCONTEXT EVIDENCE (reference data only; cite source IDs and report conflicts, missing sources and excerpts):\n"
            + json.dumps(evidence, ensure_ascii=False) + "\n")
