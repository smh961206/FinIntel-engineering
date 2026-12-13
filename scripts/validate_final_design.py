"""Offline design lint. Does not execute Docker, SQL, CI, application or external calls."""
from pathlib import Path
import re, json, yaml
ROOT=Path(__file__).resolve().parents[1]
def y(p): return yaml.safe_load((ROOT/p).read_text())
def read(p): return (ROOT/p).read_text()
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
    assert all(n in compose['secrets'] for n in s[k]['secrets'])
    assert (ROOT/s[k]['build']['dockerfile']).is_file()
assert s['migrate']['depends_on']['db']['condition']=='service_healthy'
assert s['recover']['depends_on']['migrate']['condition']=='service_completed_successfully'
for k in ('api','collector','worker','scheduler'):
    assert s[k]['depends_on']['recover']['condition']=='service_completed_successfully'
    assert 'healthcheck' in s[k]
assert [k for k,v in s.items() if 'platform_key' in v.get('secrets',[])]==['collector']
assert {k for k,v in s.items() if 'provider_key' in v.get('secrets',[])}=={'api','worker'}
assert not s['web'].get('volumes')
assert compose['networks']['database']['internal']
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
progress=y('docs/development/progress.yaml')['tasks']; assert set(progress)==ids
assert all(t['status']=='not_started' and not t['evidence'] for t in progress.values())
refs={a for t in ts for a in t['acceptance']}
required=set()
for prefix,n,digits in [('AT',38,3),('UI',32,3),('NFR',7,2),('CAP',12,2),('DB',12,2),('AI',14,2),('FLOW',16,2),('SEC',10,2),('DEP',7,2)]:
    required|={f'{prefix}-{i:0{digits}d}' for i in range(1,n+1)}
required|={'QUEUE-01','EMBED-01'}
assert required<=refs,required-refs
for path,prefixes in [('docs/development/traceability.md',{'AT','UI','NFR'}),('docs/development/poc-matrix.md',{'CAP','DB','AI','FLOW','SEC','DEP','QUEUE','EMBED'})]:
    found=set(re.findall(r'^\| ([A-Z]+-\d+) \|',read(path),re.M)); assert found=={x for x in required if x.split('-')[0] in prefixes}
assert len(list((ROOT/'docs/adr').glob('ADR-*.md')))==12
print(f'Backlog DAG: {len(ts)} tasks, no cycles; {len(required)} acceptance/POC IDs mapped; 12 ADRs; implementation NOT_STARTED')
for path in ('README.md','AGENTS.md','START-HERE.md','docs/development/contract-status.md'):
    assert (ROOT/path).is_file()
assert not (ROOT/'secrets').exists() and not (ROOT/'.env').exists()
print('PASS: static design lint only; no Docker build/run, DB migration, formal OAS validation, real APIs or runtime tests.')
