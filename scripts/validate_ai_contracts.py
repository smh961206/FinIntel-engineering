"""Offline design-contract smoke test; not a runtime or LLM quality evaluation.
Run: python -m pip install jsonschema PyYAML && python scripts/validate_ai_contracts.py
"""
from pathlib import Path
import json
import sys
import yaml
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend/src'))
from finintel.ai.prompt_governance import candidate_owns_business_rules

def load(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8'))
def validate(schema, instance):
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(instance)

def main():
    schemas = [p for domain in ('ai', 'tools') for p in (ROOT/'schemas'/domain).rglob('*.schema.json')]
    ids = set()
    for path in schemas:
        s = json.loads(path.read_text(encoding='utf-8'))
        Draft202012Validator.check_schema(s)
        assert s['$id'] not in ids, path
        ids.add(s['$id'])
    m = yaml.safe_load((ROOT/'prompts/manifest.yaml').read_text())
    t = yaml.safe_load((ROOT/'config/ai/tools.yaml').read_text())
    models = yaml.safe_load((ROOT/'config/ai/models.yaml').read_text())
    tools = {x['name']: x for x in t['tools']}
    assert len(tools) == len(t['tools']) == 14
    for x in tools.values():
        assert x['side_effect']=='read_only'
        assert (ROOT/x['input_schema']).is_file() and (ROOT/x['result_schema']).is_file()
    templates = {x['code']:x for x in m['templates']}
    assert set(templates) == {f'PT-{i:03d}' for i in range(1,28)}
    for p in [*m['layers'],m['input_schema']]: assert (ROOT/p).is_file(), p
    for x in templates.values():
        for k in ['path','output_schema']: assert (ROOT/x[k]).is_file(),x[k]
        source = x.get('business_rules_source','host_compatibility')
        assert source in ('prompt','host_compatibility'),(x['code'],source)
        if source=='prompt':
            body=(ROOT/x['path']).read_text(encoding='utf-8')
            assert candidate_owns_business_rules(x['code'],body,{}),(x['code'],'not self-contained')
            assert f"v{x['version']}" in body.splitlines()[0],(x['code'],'version mismatch')
        assert x['model_role'] in models['roles']
        assert set(x['allowed_tools']+x['planning_tools']) <= tools.keys()
        if x['allowed_modes']==['knowledge']:
            assert all(tools[k]['category']=='local' for k in x['allowed_tools'])
        if x['allowed_modes']==['web']:
            assert all(tools[k]['category']!='financial' for k in x['allowed_tools'])
    count=0; semantic=0; pos=0; neg=0
    for line in (ROOT/'evals/ai/cases.jsonl').read_text().splitlines():
        c=json.loads(line); count+=1
        schema=load(f"schemas/ai/{c['schema']}.schema.json")
        assert templates[c['task']]['output_schema']==f"schemas/ai/{c['schema']}.schema.json",c['id']
        errors=list(Draft202012Validator(schema,format_checker=FormatChecker()).iter_errors(c['output']))
        if c['kind']=='schema':
            assert bool(errors)==(c['expected']=='invalid'),(c['id'],errors)
            if errors: neg+=1
            else: pos+=1
            if not errors and c['schema'] in ['research-plan','verification-plan']:
                for step in c['output']['steps']:
                    assert step['tool_name'] in templates[c['task']]['planning_tools']
                    validate(load(tools[step['tool_name']]['input_schema']),step['arguments'])
        else:
            # Semantic expected results are specifications, not executed here.
            assert not errors,(c['id'],errors)
            semantic+=1
    print(f'PASS: {len(schemas)} schemas meta-validated; {len(templates)} templates; {len(tools)} tools; {pos} valid + {neg} invalid schema fixtures; {semantic} semantic fixtures schema-checked only (NOT semantic execution).')
if __name__=='__main__': main()
