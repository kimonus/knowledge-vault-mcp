import json
from pathlib import Path

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.shared.memory import create_client_server_memory_streams
from sqlalchemy import text

from knowledge_vault.mcp.server import create_mcp_server

CASES = json.loads(Path('scripts/client200/fixture.json').read_text())['scenarios']


@pytest.mark.integration
@pytest.mark.parametrize('case', CASES, ids=lambda c: c['scenario'])
async def test_replay(case, integration_container):
    token = AccessToken(token='synthetic', client_id='replay', subject='test-user',
                        scopes=['knowledge:read', 'knowledge:write'])
    ctx = auth_context_var.set(AuthenticatedUser(token))
    server = create_mcp_server(integration_container)
    report = {'scenario': case['scenario']}
    try:
        async with create_client_server_memory_streams() as (client_streams, server_streams), anyio.create_task_group() as tasks:
            tasks.start_soon(server._lowlevel_server.run, *server_streams,
                             server._lowlevel_server.create_initialization_options())
            async with ClientSession(*client_streams) as client:
                await client.initialize()

                async def call(name, args):
                    result = await client.call_tool(name, args)
                    if result.is_error:
                        raise RuntimeError(f'{name}: tool error')
                    return result.structured_content

                planned = case['planned_calls']
                check = await call(planned[0]['tool'], planned[0]['arguments'])
                report['candidate_matches'] = sum(len(x['matches']) for x in check['results'])
                report['candidate_errors'] = sum(bool(x.get('error')) for x in check['results'])
                report['candidate_ambiguous'] = sum(bool(x.get('identity_ambiguous')) for x in check['results'])
                report['embedding_degraded'] = check['embedding_degraded']
                if report['candidate_matches'] or report['candidate_ambiguous']:
                    report['outcome'] = 'stopped: candidate adjudication required'
                else:
                    begin = await call(planned[1]['tool'], planned[1]['arguments'])
                    batch = begin['batch_id']
                    args = dict(planned[2]['arguments'], batch_id=batch)
                    appended = await call(planned[2]['tool'], args)
                    report['accepted'] = appended['accepted']
                    report['rejected'] = [{k: item.get(k) for k in ('index', 'code', 'reason', 'field')} for item in appended['rejected']]
                    committed = await call(planned[3]['tool'], {'batch_id': batch})
                    report['readback_ids_count'] = len(committed['readback_ids'])
                    report['commit_counts'] = committed.get('counts')
                    report['readbacks'] = []
                    submitted = args['assertions']
                    for aid in committed['readback_ids']:
                        item = await call('get_knowledge', {'assertion_id': aid, 'purpose': 'maintenance'})
                        row = {k: item.get(k) for k in ('status', 'confidence', 'evidence_state', 'origin', 'kind', 'observed_at')}
                        row['content_matches_submitted'] = any(item['content'] == x['content'] for x in submitted)
                        row['sources_count'] = len(item.get('sources', []))
                        row['supersedes_present'] = item.get('supersedes_id') is not None
                        row['temporal_identities_count'] = len(item.get('temporal_identities', []))
                        report['readbacks'].append(row)
                    report['outcome'] = 'committed'
            tasks.cancel_scope.cancel()
        # Evaluator-only database inspection after the frozen client sequence. This is not
        # client readback; emit only synthetic aggregates and never server IDs or content.
        if report.get('outcome') == 'committed':
            async with integration_container.database.engine.connect() as conn:
                result = await conn.execute(text('SELECT content, kind, origin, status, confidence, evidence_state, observed_at, topics, provenance, supersedes_id FROM assertions'))
                records = {row['content']: row for row in result.mappings()}
                report['evaluator_rows'] = []
                for index, proposed in enumerate(case['planned_calls'][2]['arguments']['assertions']):
                    row = records.get(proposed['content'])
                    if row is None:
                        report['evaluator_rows'].append({'index': index, 'exact_content': False})
                        continue
                    report['evaluator_rows'].append({
                        'index': index, 'exact_content': True, 'kind': row['kind'],
                        'origin': row['origin'], 'status': row['status'],
                        'confidence': row['confidence'], 'evidence_state': row['evidence_state'],
                        'observed_at_present': row['observed_at'] is not None,
                        'topics_count': len(row['topics']), 'provenance_count': len(row['provenance']),
                        'supersedes_present': row['supersedes_id'] is not None,
                    })
                report['evaluator_source_count'] = (await conn.execute(text('SELECT count(*) FROM assertion_sources'))).scalar_one()
                links = await conn.execute(text('SELECT kind, count(*) AS n FROM assertion_links GROUP BY kind'))
                report['evaluator_typed_links'] = {row.kind: row.n for row in links}
    finally:
        auth_context_var.reset(ctx)
        print('REPLAY200 ' + json.dumps(report, ensure_ascii=False, default=str), flush=True)
