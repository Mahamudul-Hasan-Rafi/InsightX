"""Install the reviewed, registration-scoped dialect without changing target data.

Run from api/. A compare-and-swap version check prevents overwriting concurrent
curation. The full previous context is saved for review/rollback before commit.
"""
import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy import text

from app.db.session import AsyncSessionLocal, engine
from app.modules.nl_query.result_cache import bump_context_version, get_cache


async def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--apply',action='store_true')
    ap.add_argument('--out',default='../artifacts/context-fixes-2026-10-24')
    args=ap.parse_args()
    policy=json.loads((Path(__file__).parent/'curation/orbhrm_dialect_v11.json').read_text(encoding='utf-8'))
    out=Path(args.out);out.mkdir(parents=True,exist_ok=True)
    params={'ds':policy['datasource_id'],'tenant':policy['tenant_id'],'schema':policy['schema_name']}
    async with AsyncSessionLocal() as db:
        row=(await db.execute(text('''SELECT id,syntax_notes,business_rules,code_domain_map,version,is_active
            FROM datasource_dialects WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tenant
            AND UPPER(schema_name)=UPPER(:schema) FOR UPDATE'''),params)).mappings().one()
        previous=dict(row)
        same=all(row[k]==policy[k] for k in ('syntax_notes','business_rules'))
        if row['version']==11 and same:
            print('Dialect v11 already installed; no mutation')
        elif row['version']!=policy['expected_previous_version']:
            raise ValueError('Dialect version changed; review before applying')
        else:
            for field in ('syntax_notes','business_rules'):
                if not policy[field].strip() or len(policy[field])>24000:
                    raise ValueError('Curated field missing or exceeds renderer budget')
            if args.apply:
                backup=out/'dialect-pre-apply.json'
                if backup.exists():
                    raise ValueError('Refusing to overwrite the pre-apply backup')
                backup.write_text(json.dumps(previous,default=str,ensure_ascii=False,indent=2),encoding='utf-8')
                await db.execute(text('''UPDATE datasource_dialects SET syntax_notes=:syntax,business_rules=:rules,
                    version=11,updated_at=NOW(),updated_by='context-issue-fixing-2026-10-24'
                    WHERE id=:id AND version=:previous'''),
                    {'syntax':policy['syntax_notes'],'rules':policy['business_rules'],'id':row['id'],'previous':row['version']})
                version=await bump_context_version(policy['datasource_id'],db)
                await db.commit()
                get_cache().invalidate_datasource(policy['datasource_id'])
                result={'dialect_version':11,'context_version':version,'datasource_id':policy['datasource_id'],
                        'syntax_chars':len(policy['syntax_notes']),'business_rule_chars':len(policy['business_rules'])}
                (out/'dialect-installation.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
                print(json.dumps(result))
            else:
                print('Reviewed candidate v11: '+str(len(policy['business_rules']))+' business-rule characters; no mutation')
    await engine.dispose()


if __name__=='__main__':asyncio.run(main())
