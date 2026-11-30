"""Project-scoped standing approval for general Cutroom research."""
import os
import re

from autonomous_company import CompanyError, digest, exact, require
from owner_operating_policy import OwnerOperatingPolicy
from research_work_scope import development_proposal, envelope, proposal


ACTIONS = ('research-delegation-approve', 'research-delegation-revoke')
PURPOSES = ('operation', 'development')
PROVIDERS = ('gemini', 'youtube', 'tavily', 'apple')
GEMINI_INPUTS = ('project_goal', 'constraints', 'approved_public_queries', 'observed_evidence',
                 'prior_report_and_owner_feedback', 'staff_research_report')


def policy_store(root, project, version=None, *, purpose='operation'):
    require(purpose in PURPOSES,'owner_policy_scope_changed')
    prefix='research-delegation-'+project+('-development' if purpose=='development' else '')+'-v'
    if version is None:
        versions=[int(p.name[len(prefix):]) for p in root.glob(prefix+'*')
                  if re.fullmatch(r'[1-9][0-9]*',p.name[len(prefix):])]
        version=max(versions,default=1)
    return OwnerOperatingPolicy(root/(prefix+str(version)),
                                dict(mode='cutroom_research_delegation_v1',project=project,version=version,
                                     **({'purpose':'development'} if purpose=='development' else {})))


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


def settings(workflow,project,*,configured,purpose='operation'):
    parent=policy_store(workflow.store.root,project['id'],purpose=purpose)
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
        offer=development_catalog(workflow,project) if purpose=='development' else candidate(workflow,project)
    return dict(status=state,purpose=purpose,gemini_inputs=GEMINI_INPUTS,policy=grant and {k:grant[k] for k in
                ('proposal','issued_at','expires_at','account_confirmation')},
                revoked=parent.read('revoked.json') if grant else None,
                offer=offer,review_hash=digest(offer) if offer else None)


def configure(workflow,project,name,body):
    from research_workflow import general_ready
    from video_mission_one import MISSION_ACCOUNT

    purpose=body.get('purpose','operation')
    parent=policy_store(workflow.store.root,project['id'],purpose=purpose)
    if name=='research-delegation-revoke':
        exact(body,('purpose',) if 'purpose' in body else ())
        return parent.revoke()
    fields=('confirmed','purpose','providers','valid_hours','review_hash')
    exact(body,(*fields,'capabilities') if purpose=='development' else fields)
    hours,providers=body['valid_hours'],body['providers']
    require(body['confirmed'] is True and purpose in PURPOSES and type(hours) is int and 1<=hours<=720
            and isinstance(providers,list) and providers and all(name in PROVIDERS for name in providers)
            and len(set(providers))==len(providers),'owner_policy_scope_changed')
    state=settings(workflow,project,configured=general_ready(),purpose=purpose)
    require(state['offer'] and state['review_hash']==body['review_hash'],'owner_policy_scope_changed')
    if purpose=='development':
        capabilities=body['capabilities']
        require(isinstance(capabilities,list) and capabilities and all(
            isinstance(name,str) and name in state['offer'] for name in capabilities)
            and len(set(capabilities))==len(capabilities),'owner_policy_scope_changed')
        operations={}
        for name in capabilities:
            for kind,rows in state['offer'][name].items():
                group=operations.setdefault(kind,[])
                group.extend(row for row in rows if row not in group)
        require(set(operations)==set(providers),'owner_policy_scope_changed')
        gemini_inputs=sorted({item for row in operations.get('gemini',[]) for item in row['data_types']})
    else:
        require(all(name in state['offer'] for name in providers),'owner_policy_scope_changed')
        operations={name:state['offer'][name] for name in sorted(providers)}
        gemini_inputs=list(GEMINI_INPUTS) if 'gemini' in providers else []
    previous=parent.read('policy.json')
    if previous:
        parent=policy_store(workflow.store.root,project['id'],parent.binding['version']+1,purpose=purpose)
    provider_units=[dict(id=name,provider=name,max_cost_usd=0) for name in sorted(providers)]
    offer={**parent.proposal(provider_units),'valid_hours':hours,
           'account_evidence':'owner_attested_free_only_provider_status_unverified',
           'approved_by':'owner',
           'supersedes_sha256':digest(previous) if previous else None,
           'delegation_scope':dict(project=project['id'],provider_project=MISSION_ACCOUNT,purpose=purpose,
                                   operations=operations,gemini_inputs=gemini_inputs,
                                   **({'capabilities':sorted(capabilities),
                                       'capability_operations':{name:state['offer'][name] for name in sorted(capabilities)}}
                                      if purpose=='development' else {}))}
    return parent.approve(offer,digest(offer),credential())


def available_delegation(work,base,stage,key):
    route=base.get('continuation',{})
    adaptive=route.get('adaptive_evidence')
    if base.get('supplement_of') or (route and not adaptive) or work.root.exists():
        return None
    # Legacy adaptive approvals remain explicit. The unified development policy binds named tasks.
    parent=policy_store(work.root.parent,work.binding['project'])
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


REWRITE_PURPOSE='development_report_rewrite_v1'
REWRITE_DATA=['project_goal','constraints','staff_and_manager_outputs','observed_evidence',
              'development_test_feedback']


def rewrite_operations():
    from autonomous_gemini35 import ENDPOINT, MODEL
    from production_operating import unit

    return [unit(name,MODEL,ENDPOINT,REWRITE_DATA,method='POST',max_output_tokens=4096)
            for name in ('research-1','research-4')]


def task_operations(units):
    """Catalog only the four current research transports, including their HTTP method."""
    from autonomous_gemini35 import ENDPOINT
    from employee_web_research import ENDPOINT as YOUTUBE
    from mobile_catalog_evidence import HOST
    from research_work_scope import definition
    from web_research import TAVILY

    endpoints={ENDPOINT:('gemini','POST'),TAVILY:('tavily','POST'),
               YOUTUBE+'search':('youtube','GET'),YOUTUBE+'videos':('youtube','GET'),
               'https://'+HOST:('apple','GET'),'https://'+HOST+'/robots.txt':('apple','GET')}
    allowed={}
    for unit in units:
        require(unit['endpoint'] in endpoints,'owner_policy_scope_changed')
        provider,method=endpoints[unit['endpoint']]
        require(unit.get('method',method)==method,'owner_policy_scope_changed')
        row={**definition(unit),'method':method}
        rows=allowed.setdefault(provider,[])
        if row not in rows:
            rows.append(row)
    return allowed


def development_catalog(workflow, project):
    from research_quality_loop import PURPOSE, offer as quality_offer
    from research_supplement import offer as supplement_offer

    placeholder=policy_store(workflow.store.root,project['id'],purpose='development')
    prior=dict(sha256='catalog',game_evidence={})
    return {PURPOSE:task_operations(quality_offer(placeholder,prior)['units']),
            'research_improvement':task_operations(explicit_methods(supplement_offer(placeholder,prior))['units']),
            REWRITE_PURPOSE:task_operations(rewrite_operations())}


def task_delegation(store, proposal, key):
    """Use only unused stages and an exact approved named development capability."""
    if store.root.exists():
        return None
    parent=policy_store(store.root.parent,store.binding['project'],purpose='development')
    try:
        grant=parent.active(key)
    except CompanyError:
        return None
    operations=task_operations(proposal['units'])
    scope=dict(project=store.binding['project'],provider_project=proposal['provider_project'],
               purpose='development',task_purpose=proposal['purpose'],operations=operations,
               gemini_inputs=sorted({name for row in operations.get('gemini',[]) for name in row['data_types']}))
    if parent.covers(grant,store,scope):
        return parent,scope


def explicit_methods(proposal):
    operations=task_operations(proposal['units'])
    methods={row['endpoint']:row['method'] for rows in operations.values() for row in rows}
    def method_bound(unit):
        added={'fixed_app_store_filter'} if (proposal['purpose']=='research_improvement'
                                              and unit['id'].startswith('supplement-web-')) else set()
        return {**unit,'method':methods[unit['endpoint']],
                'data_types':[*unit['data_types'],*sorted(added.difference(unit['data_types']))]}
    return {**proposal,'units':[method_bound(unit) for unit in proposal['units']]}


def development_rewrite(workflow, project, body):
    """Run a separate test artifact without creating an owner review or a live report version."""
    from general_research_report import base_for, versions
    from goal_dialogue import safe_text
    from research_workflow import execute_research, research_credentials, research_store
    from video_mission_one import MISSION_ACCOUNT

    exact(body,('report_sha256','feedback'))
    safe_text(body['feedback'],1200)
    require(body['feedback'].strip(),'invalid_text')
    _,_,history=versions(workflow,project)
    require(history and history[-1]['report']['sha256']==body['report_sha256'],'general_report_changed')
    prior=history[-1]['report']
    base={**base_for(workflow,project),'version':prior['version']+1,'verified_mobile_report':True,
          'development_rewrite':REWRITE_PURPOSE,
          'previous':dict(version=prior['version'],report_sha256=prior['sha256'],
                          feedback='[개발 검증용] '+body['feedback'],manager=prior['manager'],
                          staff_claims=prior['staff']['claims'])}
    store=research_store(workflow.store.root,project,dict(
        development_rewrite=REWRITE_PURPOSE,prior_report_sha256=prior['sha256']))
    models=rewrite_operations()
    key=credential()
    proposal={**store.proposal(models),'purpose':REWRITE_PURPOSE,'provider_project':MISSION_ACCOUNT,
              'test_input_sha256':digest(base)}
    route=task_delegation(store,proposal,key)
    require(route,'owner_policy_required')
    parent,scope=route
    parent.delegate(store,proposal,scope,key)
    # The general rewrite uses report slot 1 and manager slot 4 without collection tools.
    gemini,_=research_credentials()
    return execute_research(store,key,gemini,base,{},[None,models[0],None,None,models[1]],
                            history=prior['staff']['observations'],provenance='development_provider_model_claim')


def unconnected_inventory():
    from autonomous_gemini35 import ENDPOINT, MODEL
    from collaboration_handoff import RENDER_MEASUREMENTS
    from production_operating import SOURCE_DATA, TIMELINE_DATA, VOICE_DATA
    from tts_job import ENDPOINT as TTS_ENDPOINT, MODELS as TTS_MODELS
    from video_mission_one import MISSION_ACCOUNT

    planning=['goal','owner_selection','public_research_evidence','research_limits','planning_and_script',
              'owner_revision_feedback','scoped_representative_preferences',RENDER_MEASUREMENTS]
    return [dict(task=task,provider_project=MISSION_ACCOUNT,method='POST',endpoint=endpoint,models=models,data_types=data)
            for task,endpoint,models,data in (
                ('기획·대본 협업',ENDPOINT,[MODEL],planning),
                ('편집 소스·타이밍 검토',ENDPOINT,[MODEL],sorted(set(SOURCE_DATA+TIMELINE_DATA))),
                ('장면 음성 제작 검증',TTS_ENDPOINT,list(TTS_MODELS),VOICE_DATA))]
