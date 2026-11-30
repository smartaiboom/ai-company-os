"""Read-only checkpoints for stopped general research stages."""
from datetime import datetime

from autonomous_company import CompanyError, digest, now, require
from web_research import evidence_catalog


def checkpoint(store, ledger):
    from research_workflow import linked_attempt

    failed = [(name, row) for name, row in ledger.items()
              if (row['result'] or {}).get('status') != 'completed']
    if not failed:
        return None
    completed = sorted(name for name, row in ledger.items()
                       if (row['result'] or {}).get('status') == 'completed')
    names = sorted((path for path in store.root.glob('observation-*.json')
                    if path.stem.rsplit('-', 1)[1].isdigit()), key=lambda path: int(path.stem.rsplit('-', 1)[1]))
    observations = [store.read(path.name) for path in names]
    saved_result = store.read('research-result.json')
    if saved_result:
        observations = saved_result['observations']
    catalog = evidence_catalog(observations)
    response = {}
    eligible = False
    if len(failed) == 1:
        name, row = failed[0]
        attempt = linked_attempt(store, name, row)
        recorded = ((row['result'] or {}).get('diagnostics') or {}).get('provider_response', {})
        response = recorded
        eligible = bool(attempt and attempt.get('provider_response') == recorded
                        and recorded.get('http_status') == 400 and recorded.get('status') == 'INVALID_ARGUMENT'
                        and not recorded.get('reason') and not attempt.get('response_received')
                        and observations and not saved_result)
    return dict(observations=observations, completed=completed, failed=sorted(name for name, _ in failed),
                sources=len(catalog), response=response, eligible=eligible, ledger_sha256=digest(ledger),
                excluded_units=sorted(ledger),
                excluded_payloads=sorted(row['reservation']['payload_sha256'] for row in ledger.values()))


def choose(store, state, route):
    require(state and not store.read('continuation.json') and
            (route == 'hold' or route in ('collect', 'report') and state['eligible']
             or route == 'contract_repair' and state.get('contract_repair')
             or route == 'development_contract' and state.get('development_contract')
             or route == 'adaptive_evidence' and state.get('adaptive_evidence')), 'research_continuation_blocked')
    record = dict(route=route, checkpoint=state, checkpoint_sha256=digest(state), at=now())
    store.write('continuation.json', record)
    return record


def contract_repair_offer(source, base, state, ledger):
    """Only a confirmed first-step option rejection can enter this repair path."""
    from research_work_scope import envelope
    from research_workflow import ENDPOINT, MODEL, linked_attempt

    if (base.get('continuation') or base.get('previous') or not state or state['observations']
            or set(ledger) != {'research-0'} or source.read('revoked.json')
            or source.read('research-result.json') or source.read('manager-review.json')):
        return None
    work = envelope(source, base)
    original, stage = work.read('policy.json'), source.read('policy.json')
    if not original or not stage or work.read('revoked.json'):
        return None
    expiry = min(original['expires_at'], stage['expires_at'])
    if datetime.fromisoformat(expiry) <= datetime.fromisoformat(now()):
        return None
    charges = work.attempts()
    if set(charges) != {'gemini-0'}:
        return None
    row, charge = ledger['research-0'], charges['gemini-0']
    if any(not item['result'] or item['result']['status'] != 'failed_or_uncertain' for item in (row, charge)):
        return None
    reservation, spent = row['reservation'], charge['reservation']
    unit = reservation['unit']
    if (unit not in stage['proposal']['units'] or (unit['model'], unit['endpoint']) != (MODEL, ENDPOINT)
            or original['proposal']['initial_stage_sha256'] != digest(stage['proposal'])
            or reservation['policy_hash'] != digest(stage) or spent['policy_hash'] != digest(original)
            or spent['payload_sha256'] != digest(dict(operation=unit, payload_hash=reservation['payload_sha256']))):
        return None
    attempt = linked_attempt(source, 'research-0', row)
    proof = row['result'].get('diagnostics', {})
    if (not attempt or attempt.get('response_received') is not True or attempt.get('provider_response')
            or attempt.get('reason') != 'research_step_invalid' or attempt.get('failure_type') != 'local_validation_failed'
            or attempt.get('decision_rejection', {}).get('rule') != 'option_not_allowed'
            or proof != charge['result'].get('diagnostics')):
        return None
    observed = dict(attempt_id=attempt['id'], total_tokens=attempt.get('usage', {}).get('total_tokens'),
                    **attempt['decision_rejection'])
    if (type(observed['total_tokens']) is not int or observed['total_tokens'] <= 0
            or proof.get('decision_receipt') != observed):
        return None
    budget = original['proposal']['limits'].copy()
    budget['gemini'] -= 1
    receipt = dict(stage_grant=digest(stage), work_grant=digest(original), work_ledger=digest(charges),
                   rejected_response=observed['response_sha256'], remaining=budget, expires_at=expiry)
    return dict(receipt=receipt, work=work)


def checked_contract_repair(store, base, credential=None, *, scope):
    from research_workflow import continuation_source, parent_store

    continuation = base['continuation']
    source = parent_store(store, continuation)
    snapshot = continuation_source(store, continuation)
    original_base = {key:value for key,value in base.items() if key != 'continuation'}
    repair = contract_repair_offer(source, original_base, snapshot, source.attempts())
    require(repair and snapshot['contract_repair'] == repair['receipt'], 'research_continuation_blocked')
    parent_scope = source.read('policy.json')['proposal']
    require(scope['units'] == parent_scope['units'], 'owner_policy_scope_changed')
    if credential is not None:
        repair['work'].active(credential)
        source.active(credential)
    return repair['receipt']

def development_contract_offer(source, base, state, ledger):
    from decision_recovery import received_contract_stop
    from research_work_scope import CORRECTABLE_RULES, envelope
    from research_workflow import ENDPOINT, MODEL, linked_attempt

    prior = base.get('continuation', {})
    if (not state or state['observations'] or base.get('previous')
            or prior and not prior.get('contract_repair') or set(ledger) != {'research-0'}
            or source.read('revoked.json') or source.read('research-result.json') or source.read('manager-review.json')):
        return None
    row = ledger['research-0']
    proof = received_contract_stop(row, linked_attempt(source, 'research-0', row))
    if not proof or proof['rule'] not in CORRECTABLE_RULES:
        return None
    prior = base.get('continuation', {})
    if prior and not prior.get('development_contract'):
        return None
    work = envelope(source, base)
    stage, policy = source.read('policy.json'), work.read('policy.json')
    charges = work.attempts()
    if not stage or not policy or work.read('revoked.json') or set(charges) != {'gemini-0'}:
        return None
    reservation = row['reservation']
    operation = reservation['unit']
    charge = charges['gemini-0']
    if ((operation['model'], operation['endpoint']) != (MODEL, ENDPOINT) or operation not in stage['proposal']['units']
            or reservation['policy_hash'] != digest(stage)
            or policy['proposal']['initial_stage_sha256'] != digest(stage['proposal'])
            or charge['reservation']['policy_hash'] != digest(policy)
            or charge['reservation']['payload_sha256'] != digest(dict(operation=operation,payload_hash=proof['failed_payload_sha256']))
            or not charge['result'] or charge['result']['status'] != 'failed_or_uncertain'
            or charge['result'].get('diagnostics') != row['result'].get('diagnostics')):
        return None
    return dict(stage_grant=digest(stage),work_grant=digest(policy),work_ledger=digest(charges),
                prior_continuation=prior,rule=proof['rule'])


def checked_development_contract(store, base, scope, credential=None):
    from research_workflow import continuation_source, parent_store
    from research_work_scope import envelope

    continuation=base['continuation']
    source=parent_store(store,continuation)
    snapshot=continuation_source(store,continuation)
    parent={key:value for key,value in base.items() if key!='continuation'}
    prior=snapshot['development_contract']['prior_continuation']
    if prior:
        parent['continuation']=prior
    proof=development_contract_offer(source,parent,snapshot,source.attempts())
    require(proof and proof==snapshot['development_contract'],'research_continuation_blocked')
    stage=source.read('policy.json')
    require([unit for unit in scope['units'] if not unit['id'].startswith('correct-')]==stage['proposal']['units'],
            'owner_policy_scope_changed')
    if credential is not None:
        work=envelope(source,parent)
        work.check_credential(work.read('policy.json'),credential)
        source.check_credential(stage,credential)
    return proof


def adaptive_evidence_offer(source, base, state, ledger):
    """Recognize a delivered evidence rejection and authenticate its preserved collection."""
    from decision_recovery import received_contract_stop
    from research_work_scope import envelope, operation_kind
    from research_workflow import ENDPOINT, GENERAL_CONTRACT_VERSION, MODEL, linked_attempt

    if (not state or len(state['failed']) != 1 or not state['observations']
            or base.get('previous') or source.read('revoked.json')
            or source.read('research-result.json') or source.read('manager-review.json')):
        return None
    prior = base.get('continuation', {})
    if prior and not prior.get('development_contract'):
        return None
    work = envelope(source, base)
    stage, policy = source.read('policy.json'), work.read('policy.json')
    if (not stage or not policy or work.read('revoked.json')
            or stage['proposal']['decision_contract'] != GENERAL_CONTRACT_VERSION
            or policy['proposal'].get('mode') != 'development_scope'
            or policy['proposal']['initial_stage_sha256'] != digest(stage['proposal'])):
        return None
    try:
        check_evidence_lineage(source, base, prior)
    except CompanyError:
        return None
    failed, = state['failed']
    observations = state['observations']
    if failed != f'research-{len(observations)}':
        return None
    attempt = linked_attempt(source, failed, ledger[failed])
    rejection = received_contract_stop(ledger[failed], attempt)
    if (not rejection or rejection['rule'] != 'insufficient_independent_evidence'
            or (attempt['model'], attempt['endpoint']) != (MODEL, ENDPOINT)):
        return None

    expected = {failed}
    queries = []
    for index, row in enumerate(observations):
        model = f'research-{index}'
        selection = linked_attempt(source, model, ledger[model]) if model in ledger else None
        if (not selection or selection['status'] != 'completed'
                or selection['response_hash'] != digest(dict(decision=dict(
                    tool=row['tool'], option=row['option'], claims=[], feasibility='')))):
            return None
        expected.add(model)
        if row['tool'] == 'web_search' and row['status'] in ('observed', 'empty') and 'general-web' in ledger:
            reserve = ledger['general-web']['reservation']
            query = reserve['unit']['approved_queries'].get(row['option'])
            if not query or reserve['payload_sha256'] != digest(dict(
                    tool=row['tool'], option=row['option'], value=query)):
                return None
            expected.add('general-web')
        elif row['tool'] == 'youtube_sample' and row['status'] == 'empty' and not row['sources'] and 'youtube-search' in ledger:
            query = ledger['youtube-search']['reservation']['unit']['query']
            expected.add('youtube-search')
        else:
            return None
        queries.append(query)
    if expected != set(ledger) or 'youtube-search' not in expected:
        return None

    charges = work.attempts()
    if len(charges) != len(ledger):
        return None
    for row in ledger.values():
        reserve = row['reservation']
        operation = reserve['unit']
        charged = digest(dict(operation=operation, payload_hash=reserve['payload_sha256']))
        matches = [item for item in charges.values() if item['reservation']['payload_sha256'] == charged]
        if (reserve['policy_hash'] != digest(stage) or operation not in stage['proposal']['units']
                or len(matches) != 1):
            return None
        charge = matches[0]
        if (charge['reservation']['policy_hash'] != digest(policy)
                or not work.allows(policy['proposal'], charge['reservation']['unit'])
                or charge['reservation']['unit']['provider'] != operation_kind(operation)
                or not charge['result'] or charge['result']['status'] != row['result']['status']
                or charge['result'].get('diagnostics') != row['result'].get('diagnostics')):
            return None
    return dict(stage_sha256=digest(stage), work_sha256=digest(policy), work_ledger_sha256=digest(charges),
                queries=queries, prior_continuation=prior, observation_sha256=[digest(row) for row in observations], **rejection)


def checked_adaptive_evidence(store, base, credential=None):
    from research_work_scope import envelope
    from research_workflow import continuation_source, parent_store

    continuation = base['continuation']
    source = parent_store(store, continuation)
    saved = continuation_source(store, continuation)
    parent = {key: value for key, value in base.items()
              if key not in ('continuation', 'adaptive_sample', 'verified_mobile_report')}
    prior = saved['adaptive_evidence']['prior_continuation']
    if prior:
        parent['continuation'] = prior
    ledger = source.attempts()
    state = adaptive_checkpoint(source, parent, checkpoint(source, ledger), ledger)
    require(state and state == saved, 'research_continuation_blocked')
    if credential is not None:
        work = envelope(source, parent)
        work.check_credential(work.read('policy.json'), credential)
        stage = source.read('policy.json')
        source.check_credential(stage, credential)
        check_evidence_lineage(source, parent, prior, credential)
    return saved


def adaptive_checkpoint(source, base, state, ledger):
    proof = adaptive_evidence_offer(source, base, state, ledger)
    if proof:
        excluded = proof['prior_continuation'].get('excluded_payloads', [])
        return {**state, 'adaptive_evidence': proof,
                'excluded_payloads': sorted(set(state['excluded_payloads'] + excluded))}



def check_evidence_lineage(source, base, prior, credential=None):
    """Verify archived grants without reactivating their expired transmission permissions."""
    from research_workflow import continuation_source, parent_store
    from research_work_scope import envelope

    while prior:
        saved = continuation_source(source, prior)
        source = parent_store(source, prior)
        work = envelope(source, base)
        stage, grant = source.read('policy.json'), work.read('policy.json')
        proof = saved.get('development_contract') or saved.get('contract_repair')
        require(proof and stage and grant and not work.read('revoked.json')
                and (digest(stage), digest(grant), digest(work.attempts())) ==
                    tuple(proof[key] for key in ('stage_grant', 'work_grant', 'work_ledger')),
                'research_continuation_blocked')
        if credential is not None:
            source.check_credential(stage, credential)
            work.check_credential(grant, credential)
        prior = proof.get('prior_continuation')
