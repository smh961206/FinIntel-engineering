"""Offline design lint. Does not execute Docker, SQL, CI, application or external calls."""
from pathlib import Path
import re, json, yaml
from urllib.parse import unquote
from task_context import read_plan
from confirmed import load_decisions
ROOT=Path(__file__).resolve().parents[1]
def y(p): return yaml.safe_load((ROOT/p).read_text())
def read(p): return (ROOT/p).read_text()
def secret_sources(service):
    return {
        item if isinstance(item,str) else item['source']
        for item in service.get('secrets',[])
    }
compose=y('compose.yaml'); s=compose['services']
batch_workers=('batch-worker-1','batch-worker-2')
runtime=('api','collector','worker','scheduler',*batch_workers)
assert set(s)=={'db','migrate','recover','web',*runtime}
assert 'batch_analysis' not in s['worker']['environment']['FININTEL_WORKER_QUEUES'].split(',')
for k in batch_workers:
    assert s[k]['environment']['FININTEL_WORKER_QUEUES']=='batch_analysis'
    assert s[k]['environment']['FININTEL_WORKER_MAINTENANCE']=='0'
assert [k for k,v in s.items() if 'ports' in v]==['web']
assert s['web']['ports']==['127.0.0.1:${FININTEL_PORT:-8080}:8080']
for k in (*runtime,'migrate','recover'):
    assert s[k]['user']=='10001:10001' and s[k]['read_only'] and 'ALL' in s[k]['cap_drop']
    assert 'no-new-privileges:true' in s[k]['security_opt']
    assert s[k]['environment']['FININTEL_REMOTE_ENABLED']=='false'
    assert all(':' in x for x in s[k]['tmpfs'])
    assert all(n in compose['networks'] for n in s[k]['networks'])
    assert all(n in compose['secrets'] for n in secret_sources(s[k]))
    assert (ROOT/s[k]['build']['dockerfile']).is_file()
assert s['migrate']['depends_on']['db']['condition']=='service_healthy'
assert s['recover']['depends_on']['migrate']['condition']=='service_completed_successfully'
for k in runtime:
    assert s[k]['depends_on']['recover']['condition']=='service_completed_successfully'
    assert 'healthcheck' in s[k]
assert [k for k,v in s.items() if 'platform_key' in secret_sources(v)]==['collector']
assert {k for k,v in s.items() if 'provider_key' in secret_sources(v)}=={'api','worker',*batch_workers}
assert not s['web'].get('volumes')
assert compose['networks']['database']['internal']
assert compose['networks']['frontend']['internal']
assert not compose['networks']['edge'].get('internal',False)
assert set(s['web']['networks'])=={'frontend','edge'}
assert all('edge' not in s[k].get('networks',[]) for k in ('db',*runtime,'migrate','recover'))
c=y('config/defaults.yaml'); assert c['runtime']['mode']=='fake' and not c['runtime']['capture_enabled'] and not c['runtime']['paid_calls_enabled']
assert c['budget']['daily_limit']==c['budget']['monthly_limit']=='0'
assert c['media']['retention_days']==7 and c['media']['keep_images'] and c['media']['keep_text'] and c['media']['protect_pending']
assert c['access']['bind']=='127.0.0.1' and not c['access']['lan_enabled'] and not c['access']['remote_enabled']
for p in c['contracts'].values(): assert (ROOT/p).is_file(),p
print('Compose structural lint: 8 resident + 2 one-shot services; loopback, secret scopes, startup and safe defaults checked (NOT docker compose config)')
b=read_plan(ROOT/'docs/development/backlog.yaml'); ts=b['tasks']; ids={t['id'] for t in ts}; assert len(ids)==len(ts)
assert b['first_task']=='POC-00'
graph={t['id']:set(t['depends_on']) for t in ts}; assert all(v<=ids for v in graph.values())
done=set()
while done!=ids:
    nxt={k for k,v in graph.items() if k not in done and v<=done}; assert nxt,'task cycle';done|=nxt
p=read_plan(ROOT/'docs/development/progress.yaml'); progress=p['tasks']; assert set(progress)==ids
# 现行状态只读主表。历史明细必须可定位，防止错链或迁移漏项。
history_dir = ROOT/'docs/history/progress'
archive = ROOT/p['cross_module_history']
assert archive == history_dir/'cross-module.yaml'
history_files = {archive}
for key, state in progress.items():
    if 'history' in state:
        path = ROOT/state['history']
        assert path == history_dir/f'{key}.yaml', key
        history_files.add(path)
assert history_files == set(history_dir.glob('*.yaml')), 'progress history index mismatch'
for path in sorted(history_files):
    detail = read_plan(path)
    assert detail, path
    active = p if path == archive else progress[path.stem]
    assert not detail.keys() & active.keys(), (path, detail.keys() & active.keys())
statuses={'not_started','in_progress','blocked','mock_only','failed','passed'}
backlog_status={t['id']:t['status'] for t in ts}
for task_id,state in progress.items():
    assert state['status'] in statuses,task_id
    assert state['status']==backlog_status[task_id],task_id
    if state['status']=='passed':
        assert all(backlog_status[dep]=='passed' for dep in graph[task_id]),task_id
    assert isinstance(state['evidence'],list),task_id
    for requirement in state.get('requirement_documents',[]):
        assert (ROOT/requirement).is_file(),(task_id,requirement)
    if state['status']=='not_started':
        assert not state['evidence'],task_id
    else:
        assert state['evidence'],task_id
        for evidence in state['evidence']:
            assert (ROOT/evidence).is_file(),(task_id,evidence)
# 并行开发只能提前进入离线实施，正式验收仍检查原始依赖。
for task in ts:
    if 'offline_depends_on' not in task:
        continue
    offline=set(task['offline_depends_on'])
    required_gates=graph[task['id']]
    assert task['approval']=='offline' and offline<=required_gates,task['id']
    assert {dep for dep in required_gates if dep.startswith('POC-')}<=offline,task['id']
    if task['status'] in {'in_progress','passed'}:
        gates=required_gates if task['status']=='passed' else offline
        assert all(backlog_status[dep]=='passed' for dep in gates),task['id']
print('Backlog and progress dependency checks passed')
print(f"确认需求 {len(load_decisions(ts))} 项，已核对编号、归属与发布依赖")
refs={a for t in ts for a in t['acceptance']}
required=set()
for prefix,n,digits in [('AT',63,3),('UI',49,3),('NFR',7,2),('AVAT',6,2),('CAP',12,2),('DB',12,2),('AI',14,2),('FLOW',17,2),('SEC',10,2),('DEP',7,2)]:
    required|={f'{prefix}-{i:0{digits}d}' for i in range(1,n+1)}
required|={'QUEUE-01','EMBED-01'}|{f'MOBAT-{i:02d}' for i in range(10)}
assert required==refs, required^refs
release=next(task for task in ts if task['id']=='M5-04')
assert set(release['release_coverage'])=={'AT','UI','AVAT','NFR'}
runtime_checks=set(re.findall(r'^\| (FLOW-\d+) \|',read('docs/architecture/runtime-validation.md'),re.M))
assert runtime_checks=={ref for ref in refs if ref.startswith('FLOW-')},runtime_checks
for path,prefixes in [('docs/development/traceability.md',{'AT','UI','NFR','AVAT'}),('docs/development/poc-matrix.md',{'CAP','DB','AI','FLOW','SEC','DEP','QUEUE','EMBED'})]:
    expected_ids={x for x in required if x.split('-')[0] in prefixes}
    rows=re.findall(r'^\| (?:\[([A-Z]+-\d+)\]\([^)]+\)|([A-Z]+-\d+)) \|[^|]*\|([^|]+)\|',read(path),re.M)
    rows=[(linked_id or plain_id,task_column) for linked_id,plain_id,task_column in rows]
    found={acceptance_id for acceptance_id,_ in rows}
    assert found==expected_ids and len(rows)==len(found),(path,found^expected_ids)
    for acceptance_id,task_column in rows:
        mapped=set(re.findall(r'\b(?:M\d+-F?\d+|POC-\d+|MOB-(?:P\d+|M\d+))\b',task_column))
        expected={task['id'] for task in ts if acceptance_id in task['acceptance']}
        assert mapped==expected,(path,acceptance_id,mapped^expected)
mobile_rows=re.findall(r'^\| (MOB-\w+) \| (MOBAT-\d+) \|',read('docs/development/mobile-media.md'),re.M)
assert len(mobile_rows)==len({task_id for task_id,_ in mobile_rows})==10
assert {(task_id,acceptance_id) for task_id,acceptance_id in mobile_rows}=={
    (task['id'],acceptance_id) for task in ts for acceptance_id in task['acceptance']
    if acceptance_id.startswith('MOBAT-')
}
adr_dir=ROOT/'docs/adr'
adr_files={path.stem for path in adr_dir.glob('ADR-*.md')}
assert adr_files
adr_index={}
for line in read('docs/adr/README.md').splitlines():
    match=re.fullmatch(
        r'\| \[(ADR-\d{3})\]\((ADR-\d{3}\.md)\) \| .+ \| ([A-Za-z0-9_-]+) \|',
        line,
    )
    if not match: continue
    adr_id, filename, status=match.groups()
    assert adr_id not in adr_index,adr_id
    assert filename==f'{adr_id}.md',line
    assert (adr_dir/filename).is_file(),filename
    adr_index[adr_id]=status
assert set(adr_index)==adr_files,(adr_files-set(adr_index),set(adr_index)-adr_files)
for adr_id,indexed_status in adr_index.items():
    status_match=re.search(r'^- 状态：(.+?)\s*$',read(f'docs/adr/{adr_id}.md'),re.M)
    assert status_match,(adr_id,'missing status')
    file_status=status_match.group(1)
    if adr_id=='ADR-017':
        assert indexed_status=='partially_superseded_for_bilibili_list_by_ADR-022'
    elif file_status.startswith('accepted') or file_status.startswith('需求已接受'):
        assert indexed_status.startswith('accepted'),(adr_id,file_status,indexed_status)
    elif file_status.startswith('superseded'):
        assert indexed_status.startswith('superseded'),(adr_id,file_status,indexed_status)
    elif file_status.startswith('proposed'):
        assert indexed_status.startswith('proposed'),(adr_id,file_status,indexed_status)
    else:
        raise AssertionError((adr_id,'unknown ADR status',file_status))
progress_adr_refs={
    Path(evidence).stem
    for task in progress.values()
    for evidence in task['evidence']
    if re.fullmatch(r'docs/adr/ADR-\d{3}\.md',evidence)
}
assert progress_adr_refs<=adr_files,progress_adr_refs-adr_files
assert {'ADR-013','ADR-014','ADR-015'}<=progress_adr_refs,progress_adr_refs
poc=y('docs/development/poc/POC-00/upstreams.yaml'); assert poc['version']=='1.0'; assert len(poc['repositories'])==3
for repo in poc['repositories']:
    assert re.fullmatch(r'[0-9a-f]{40}',repo['commit']),repo['key']
poc_dir=ROOT/'docs/development/poc/POC-00'
for sbom_path in poc['sboms'].values():
    assert (poc_dir/sbom_path).is_file(),sbom_path
for repo in poc['repositories']:
    lock=repo.get('dependency_lock',{}).get('audit_snapshot')
    if lock: assert (poc_dir/lock).is_file(),lock
env=y('docs/development/poc/POC-00/environment.yaml'); assert env['tools']['python']=='3.12.12'; assert env['docker']['smoke_test']['exit_code']==0
audit=json.loads(read('docs/development/poc/POC-00/security-audit.json'))
assert audit['bili_video_production_snapshot']['severity']['critical']==1
for sbom in (poc_dir/'sbom').glob('*.cdx.json'):
    data=json.loads(sbom.read_text()); assert data['bomFormat']=='CycloneDX' and data['components']
counts={s:sum(1 for v in progress.values() if v['status']==s) for s in statuses}
print(f"Backlog DAG: {len(ts)} tasks, no cycles; {len(required)} acceptance/POC IDs mapped; {len(adr_files)} ADRs; progress={{{', '.join(f'{k}: {counts[k]}' for k in sorted(counts) if counts[k])}}}")
for path in ('README.md','AGENTS.md','START-HERE.md','docs/development/contract-status.md'):
    assert (ROOT/path).is_file()
entry = read("START-HERE.md")
for decision in ("ADR-029", "ADR-030"):
    assert decision in entry and decision in read("docs/architecture/live-room-binding-v2.md")
assert "按数字 UID 查询开播状态" in entry
assert "使用该 `web_rid` 查询开播状态" not in entry
# 只校验仓库相对文件路径，网页、标题锚点和代码示例不在此检查范围内。
documents = [ROOT / name for name in ('README.md', 'AGENTS.md', 'START-HERE.md')]
documents.extend(path for path in (ROOT / 'docs').rglob('*.md') if 'evidence' not in path.parts)
for document in documents:
    prose = re.sub(r'```.*?```', '', document.read_text(encoding='utf-8'), flags=re.S)
    for target in re.findall(r'\[[^\]\n]*\]\(([^)\n ]+)\)', prose):
        if target.startswith(('#', 'https://', 'http://', 'mailto:', '/')):
            continue
        relative = unquote(target.split('#', 1)[0])
        destination = (document.parent / relative).resolve()
        assert destination.is_relative_to(ROOT) and destination.exists(), (document, target)
assert not (ROOT/'secrets').exists() and not (ROOT/'.env').exists()
print('PASS: static design lint only; no Docker build/run, DB migration, formal OAS validation, real APIs or runtime tests.')
