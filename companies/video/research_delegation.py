"""Project-scoped standing approval for general Cutroom research."""
import os
import re

from autonomous_company import CompanyError, digest, exact, require
from owner_operating_policy import OwnerOperatingPolicy
from research_work_scope import development_proposal, envelope, proposal


ACTIONS = ('research-delegation-approve', 'research-delegation-revoke')
PURPOSES = ('operation', 'development')
PROVIDERS = ('gemini', 'youtube', 'tavily')
GEMINI_INPUTS = ('project_goal', 'constraints', 'approved_public_queries', 'observed_evidence',
                 'prior_report_and_owner_feedback', 'staff_research_report')


def policy_store(root, project, version=None):
    prefix='research-delegation-'+project+'-v'
    if version is None:
        versions=[int(p.name[len(prefix):]) for p in root.glob(prefix+'*')
                  if re.fullmatch(r'[1-9][0-9]*',p.name[len(prefix):])]
        version=max(versions,default=1)
    return OwnerOperatingPolicy(root/(prefix+str(version)),
                                dict(mode='cutroom_research_delegation_v1',project=project,version=version))


def credential():
    from research_workflow import general_ready, research_credentials

    require(general_ready(),'research_search_disabled')
    gemini,search=research_credentials()
    return digest([gemini,search,os.getenv('YOUTUBE_DATA_API_KEY','')])


def candidate(workflow,project):
    from general_research_report import base_for
    from research_workflow import available

    base={**base_for(workflow,project),'version':1}
    words=project['goal'].splitlines()[0][:120]
    general={'topic':words,'sources':words+' 자료 출처 공식 미디어'}
    revised={'topic':words+' 최근 영상 공개 조회수 표본','sources':words+' 공식 발표 미디어 이용 정책'}
    plans=[
        (base,general),
        ({**base,'revision_plan':{'missing':['rights_conditions']}},revised),
        ({**base,'adaptive_sample':True,'verified_mobile_report':True},general),
        ({**base,'adaptive_sample':True},general),
    ]
    allowed={}
    for seed,queries in plans:
        store,_,_,stage=available(workflow,project,(seed,queries,None,None))
        for kind,operations in proposal(envelope(store,seed),stage)['allowed'].items():
            catalog=allowed.setdefault(kind,[])
            catalog.extend(row for row in operations if row not in catalog)
    return allowed


def settings(workflow,project,*,configured):
    parent=policy_store(workflow.store.root,project['id'])
    grant=parent.read('policy.json')
    state='disabled'
    if grant:
        if parent.read('revoked.json'):
            state='revoked'
        else:
            try:
                parent.active(credential())
                state='active'
            except CompanyError as exc:
                state=exc.code
    offer=None
    if configured and state in ('disabled','revoked','owner_policy_expired'):
        offer=candidate(workflow,project)
    return dict(status=state,gemini_inputs=GEMINI_INPUTS,policy=grant and {k:grant[k] for k in
                ('proposal','issued_at','expires_at','account_confirmation')},
                revoked=parent.read('revoked.json') if grant else None,
                offer=offer,review_hash=digest(offer) if offer else None)


def configure(workflow,project,name,body):
    from research_workflow import general_ready
    from video_mission_one import MISSION_ACCOUNT

    parent=policy_store(workflow.store.root,project['id'])
    if name=='research-delegation-revoke':
        exact(body,())
        return parent.revoke()
    exact(body,('confirmed','purpose','providers','valid_hours','review_hash'))
    hours,providers,purpose=body['valid_hours'],body['providers'],body['purpose']
    require(body['confirmed'] is True and purpose in PURPOSES and type(hours) is int and 1<=hours<=720
            and isinstance(providers,list) and providers and all(name in PROVIDERS for name in providers)
            and len(set(providers))==len(providers),'owner_policy_scope_changed')
    state=settings(workflow,project,configured=general_ready())
    require(state['offer'] and state['review_hash']==body['review_hash'],'owner_policy_scope_changed')
    require(all(name in state['offer'] for name in providers),'owner_policy_scope_changed')
    previous=parent.read('policy.json')
    if previous:
        parent=policy_store(workflow.store.root,project['id'],parent.binding['version']+1)
    provider_units=[dict(id=name,provider=name,max_cost_usd=0) for name in sorted(providers)]
    offer={**parent.proposal(provider_units),'valid_hours':hours,
           'account_evidence':'owner_attested_free_only_provider_status_unverified',
           'approved_by':'owner',
           'supersedes_sha256':digest(previous) if previous else None,
           'delegation_scope':dict(project=project['id'],provider_project=MISSION_ACCOUNT,purpose=purpose,
                                   operations={name:state['offer'][name] for name in sorted(providers)},
                                   gemini_inputs=list(GEMINI_INPUTS) if 'gemini' in providers else [])}
    return parent.approve(offer,digest(offer),credential())


def available_delegation(work,base,stage,key):
    route=base.get('continuation',{})
    adaptive=route.get('adaptive_evidence')
    if base.get('supplement_of') or (route and not adaptive) or work.root.exists():
        return None
    parent=policy_store(work.root.parent,work.binding['project'])
    if not parent.read('policy.json'):
        return None
    try:
        grant=parent.active(key)
    except CompanyError:
        return None
    offer=development_proposal(work,stage,adaptive=True) if adaptive else proposal(work,stage)
    scope=dict(project=work.binding['project'],provider_project=offer['provider_project'],
               purpose='development' if adaptive else 'operation',operations=offer['allowed'],
               gemini_inputs=offer['gemini_inputs'])
    if not parent.covers(grant,work,scope):
        return None
    return parent,grant,offer,scope
