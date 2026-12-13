"""Offline design lint. Does not execute Docker, SQL, CI, application or external calls."""
from pathlib import Path
import re, json, yaml
ROOT=Path(__file__).resolve().parents[1]
def y(p): return yaml.safe_load((ROOT/p).read_text())
def read(p): return (ROOT/p).read_text()
def secret_sources(service):
    return {
        item if isinstance(item,str) else item['source']
        for item in service.get('secrets',[])
    }
compose=y('compose.yaml'); s=compose['services']
assert set(s)=={'db','migrate','recover','api','collector','worker','scheduler','web'}
assert [k for k,v in s.items() if 'ports' in v]==['web']
assert s['web']['ports']==['127.0.0.1:${FININTEL_PORT:-8080}:8080']
for k in ('api','collector','worker','scheduler','migrate','recover'):
    assert s[k]['user']=='10001:10001' and s[k]['read_only'] and 'ALL' in s[k]['cap_drop']
    assert 'no-new-privileges:true' in s[k]['security_opt']
    assert s[k]['environment']['FININTEL_REMOTE_ENABLED']=='false'
    assert all(':' in x for x in s[k]['tmpfs'])
    assert all(n in compose['networks'] for n in s[k]['networks'])
    assert all(n in compose['secrets'] for n in secret_sources(s[k]))
    assert (ROOT/s[k]['build']['dockerfile']).is_file()
assert s['migrate']['depends_on']['db']['condition']=='service_healthy'
assert s['recover']['depends_on']['migrate']['condition']=='service_completed_successfully'
for k in ('api','collector','worker','scheduler'):
    assert s[k]['depends_on']['recover']['condition']=='service_completed_successfully'
    assert 'healthcheck' in s[k]
assert [k for k,v in s.items() if 'platform_key' in secret_sources(v)]==['collector']
assert {k for k,v in s.items() if 'provider_key' in secret_sources(v)}=={'api','worker'}
assert not s['web'].get('volumes')
assert compose['networks']['database']['internal']
assert compose['networks']['frontend']['internal']
assert not compose['networks']['edge'].get('internal',False)
assert set(s['web']['networks'])=={'frontend','edge'}
assert all('edge' not in s[k].get('networks',[]) for k in ('db','api','collector','worker','scheduler','migrate','recover'))
c=y('config/defaults.yaml'); assert c['runtime']['mode']=='fake' and not c['runtime']['capture_enabled'] and not c['runtime']['paid_calls_enabled']
assert c['budget']['daily_limit']==c['budget']['monthly_limit']=='0'
assert c['media']['retention_days']==7 and c['media']['keep_images'] and c['media']['keep_text'] and c['media']['protect_pending']
assert c['access']['bind']=='127.0.0.1' and not c['access']['remote_enabled']
for p in c['contracts'].values(): assert (ROOT/p).is_file(),p
print('Compose structural lint: 6 resident + 2 one-shot services; loopback, secret scopes, startup and safe defaults checked (NOT docker compose config)')
b=y('docs/development/backlog.yaml'); ts=b['tasks']; ids={t['id'] for t in ts}; assert len(ids)==len(ts)
assert b['first_task']=='POC-00'
graph={t['id']:set(t['depends_on']) for t in ts}; assert all(v<=ids for v in graph.values())
done=set()
while done!=ids:
    nxt={k for k,v in graph.items() if k not in done and v<=done}; assert nxt,'task cycle';done|=nxt
p=y('docs/development/progress.yaml'); progress=p['tasks']; assert set(progress)==ids
statuses={'not_started','in_progress','blocked','mock_only','failed','passed'}
backlog_status={t['id']:t['status'] for t in ts}
for task_id,state in progress.items():
    assert state['status'] in statuses,task_id
    assert state['status']==backlog_status[task_id],task_id
    assert isinstance(state['evidence'],list),task_id
    if state['status']=='not_started':
        assert not state['evidence'],task_id
    else:
        assert state['evidence'],task_id
        for evidence in state['evidence']:
            assert (ROOT/evidence).is_file(),(task_id,evidence)
refs={a for t in ts for a in t['acceptance']}
required=set()
for prefix,n,digits in [('AT',38,3),('UI',32,3),('NFR',7,2),('CAP',12,2),('DB',12,2),('AI',14,2),('FLOW',16,2),('SEC',10,2),('DEP',7,2)]:
    required|={f'{prefix}-{i:0{digits}d}' for i in range(1,n+1)}
required|={'QUEUE-01','EMBED-01'}
assert required<=refs,required-refs
for path,prefixes in [('docs/development/traceability.md',{'AT','UI','NFR'}),('docs/development/poc-matrix.md',{'CAP','DB','AI','FLOW','SEC','DEP','QUEUE','EMBED'})]:
    found=set(re.findall(r'^\| ([A-Z]+-\d+) \|',read(path),re.M)); assert found=={x for x in required if x.split('-')[0] in prefixes}
assert len(list((ROOT/'docs/adr').glob('ADR-*.md')))==14
assert '- 状态：accepted' in read('docs/adr/ADR-013.md')
assert '- 状态：accepted' in read('docs/adr/ADR-014.md')
assert '| [ADR-013](ADR-013.md) |' in read('docs/adr/README.md')
assert '| accepted |' in next(line for line in read('docs/adr/README.md').splitlines() if '[ADR-013](ADR-013.md)' in line)
assert '| [ADR-014](ADR-014.md) |' in read('docs/adr/README.md')
assert '| accepted |' in next(line for line in read('docs/adr/README.md').splitlines() if '[ADR-014](ADR-014.md)' in line)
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
adr_count = len(list((ROOT / "docs/adr").glob("ADR-*.md")))
print(f"Backlog DAG: {len(ts)} tasks, no cycles; {len(required)} acceptance/POC IDs mapped; {adr_count} ADRs; progress={{{', '.join(f'{k}: {counts[k]}' for k in sorted(counts) if counts[k])}}}")
for path in ('README.md','AGENTS.md','START-HERE.md','docs/development/contract-status.md'):
    assert (ROOT/path).is_file()
assert not (ROOT/'secrets').exists() and not (ROOT/'.env').exists()
print('PASS: static design lint only; no Docker build/run, DB migration, formal OAS validation, real APIs or runtime tests.')
