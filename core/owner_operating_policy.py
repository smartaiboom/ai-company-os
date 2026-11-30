"""Signed owner delegation. Callers serialize control and execution under their project lock."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
import fcntl
import hmac
import os
import re
from pathlib import Path

from autonomous_company import Store, digest, now, parse, require
from autonomous_live import LiveStore


class OwnerOperatingPolicy:
    _sign = LiveStore._sign

    def __init__(self, root, binding):
        self.root=Path(root)
        self.binding=binding
        require(not any(p.is_symlink() for p in (self.root,*self.root.parents)), 'invalid_owner_policy_path')

    def read(self, name):
        path=self.root/name
        require(not path.is_symlink(), 'invalid_owner_policy_path')
        if not path.exists():
            return None
        require(path.is_file() and path.stat().st_mode & 0o077 == 0, 'invalid_owner_policy_path')
        document=parse(path.read_text())
        record=document['record']
        require(hmac.compare_digest(document['signature'],self._sign(record)), 'owner_policy_signature')
        return record

    def write(self, name, record):
        path=self.root/name
        require(not path.exists() and not path.is_symlink(), 'owner_policy_replay')
        Store.atomic(path,dict(record=record,signature=self._sign(record,create=True)))

    def proposal(self, units):
        return dict(version=1,binding=self.binding,units=units,free_only=True,max_cost_usd=0,
                    valid_hours=24,provider_quota='unknown',provider_billing='unknown',
                    automatic_retry=False,stop_on_uncertain=True)

    def approve(self, proposal, review_hash, key, *, expires_by=None):
        return self._issue(proposal, review_hash, key, expires_by=expires_by)

    def _issue(self, proposal, review_hash, key, *, expires_by=None, delegation=None):
        require(proposal['binding']==self.binding and digest(proposal)==review_hash
                and proposal['units'] and proposal['free_only'] is True
                and proposal['max_cost_usd']==0 and not self.root.exists(), 'owner_policy_scope_changed')
        issued=now()
        issued_at=datetime.fromisoformat(issued)
        expires=issued_at+timedelta(hours=proposal['valid_hours'])
        if expires_by is not None:
            expires=min(expires,datetime.fromisoformat(expires_by))
        require(expires>issued_at, 'owner_policy_expired')
        self.root.mkdir(mode=0o700)
        self.write('policy.json',dict(proposal=proposal,issued_at=issued,
            expires_at=expires.isoformat(),
            account_confirmation=('owner_attested_free_only_provider_status_unverified'
                                  if proposal.get('account_evidence') or delegation else
                                  'owner_attested_free_billing_disabled_and_budget_available'),
            credential_binding=self._sign(dict(binding=self.binding,credential=key),create=True),
            **({'delegation':delegation} if delegation else {})))

    def active(self, key):
        record=self.read('policy.json')
        require(record is not None, 'owner_policy_required')
        require(self.read('revoked.json') is None, 'owner_policy_revoked')
        require(datetime.fromisoformat(now())<datetime.fromisoformat(record['expires_at']), 'owner_policy_expired')
        require(record['proposal']['binding']==self.binding
                and record['proposal']['free_only'] is True and record['proposal']['max_cost_usd']==0,
                'owner_policy_scope_changed')
        self.check_credential(record, key)
        if record.get('delegation'):
            self._check_parent(record,key)
        return record

    def covers(self, grant, child, scope):
        allowed=grant['proposal'].get('delegation_scope',{})
        task=scope.get('task_purpose')
        permitted=allowed.get('capability_operations',{}).get(task,{}) if allowed.get('capabilities') else allowed.get('operations',{})
        return (not grant.get('delegation') and bool(allowed)
                and child.binding.get('project')==self.binding.get('project')==allowed['project']==scope['project']
                and scope['provider_project']==allowed['provider_project']
                and scope['purpose']==allowed['purpose']
                and set(scope['gemini_inputs'])<=set(allowed['gemini_inputs'])
                and (not allowed.get('capabilities') or scope.get('task_purpose') in allowed['capabilities'])
                and bool(scope['operations'])
                and all(rows and all(row in permitted.get(kind,[]) for row in rows)
                        for kind,rows in scope['operations'].items()))

    @staticmethod
    def _covers_proposal(proposal, scope):
        operations=scope['operations']
        if scope.get('task_purpose') and (proposal.get('purpose')!=scope['task_purpose']
                or proposal.get('provider_project')!=scope['provider_project']
                or sorted({name for unit in proposal['units'] if unit.get('method')=='POST'
                           and unit['endpoint'] in {row['endpoint'] for row in operations.get('gemini',[])}
                           for name in unit['data_types']})!=sorted(scope['gemini_inputs'])):
            return False
        if 'allowed' in proposal:
            # Work reservations count provider usage. The adapter checks the concrete operation.
            return (proposal['allowed']==operations and proposal.get('provider_project')==scope['provider_project']
                    and proposal.get('gemini_inputs')==scope['gemini_inputs']
                    and all(unit==dict(id=unit['id'],provider=unit.get('provider'),max_cost_usd=0)
                            and unit.get('provider') in operations for unit in proposal['units']))
        templates=[row for rows in operations.values() for row in rows]
        return all({key:value for key,value in unit.items() if key!='id'} in templates
                   for unit in proposal['units'])

    def delegate(self, child, proposal, scope, key, *, expected_parent=None, expires_by=None):
        require(child.root.parent==self.root.parent and child.root!=self.root,
                'owner_policy_scope_changed')
        with self.control_lock():
            parent=self.active(key)
            require((expected_parent is None or expected_parent==digest(parent))
                    and self.covers(parent,child,scope) and self._covers_proposal(proposal,scope),
                    'owner_policy_scope_changed')
            receipt=dict(issued_by='system',parent=self.root.name,parent_binding=self.binding,
                         parent_sha256=digest(parent),work_sha256=digest(proposal),scope=scope)
            expiry=min((parent['expires_at'],expires_by),key=datetime.fromisoformat) if expires_by else parent['expires_at']
            return child._issue(proposal,digest(proposal),key,expires_by=expiry,delegation=receipt)

    def _check_parent(self, record, key):
        receipt=record['delegation']
        parent=self._parent(receipt)
        require(receipt['issued_by']=='system' and receipt['work_sha256']==digest(record['proposal']),
                'owner_policy_scope_changed')
        grant=parent.read('policy.json')
        require(grant and not grant.get('delegation') and digest(grant)==receipt['parent_sha256'],
                'owner_policy_scope_changed')
        grant=parent.active(key)
        require(parent.covers(grant,self,receipt['scope'])
                and self._covers_proposal(record['proposal'],receipt['scope'])
                and datetime.fromisoformat(record['expires_at'])<=datetime.fromisoformat(grant['expires_at']),
                'owner_policy_scope_changed')


    def _parent(self, receipt):
        require(re.fullmatch(r'[a-zA-Z0-9_-]+',receipt['parent']) and receipt['parent']!=self.root.name,
                'owner_policy_scope_changed')
        return OwnerOperatingPolicy(self.root.parent/receipt['parent'],receipt['parent_binding'])

    def check_credential(self, record, key):
        require(hmac.compare_digest(record['credential_binding'],
                    self._sign(dict(binding=self.binding,credential=key))), 'owner_policy_key_changed')

    def revoke(self):
        with self.control_lock():
            record=self.read('policy.json')
            require(record is not None, 'owner_policy_required')
            self.write('revoked.json',dict(policy_hash=digest(record),at=now()))

    @contextmanager
    def control_lock(self):
        require(self.root.is_dir(), 'owner_policy_required')
        fd=os.open(self.root/'.control.lock',os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            yield

    def attempts(self):
        attempts={}
        for path in sorted(self.root.glob('reserve-*.json')):
            item=self.read(path.name)
            result=self.read('result-'+path.name.removeprefix('reserve-'))
            if result is not None:
                require(result['reservation_hash']==digest(item),'owner_policy_signature')
            attempts[item['unit']['id']]=dict(reservation=item,result=result)
        return attempts

    @staticmethod
    def allows(proposal, unit):
        if proposal.get('mode') != 'development_scope':
            return unit in proposal['units']
        identifier = re.fullmatch(r'([a-z][a-z-]*):[1-9][0-9]*', unit['id'])
        return bool(identifier and {**unit, 'id': identifier[1]} in proposal['units'])

    def reserve(self, key, unit, payload_hash, *, replaces=None):
        record=self.read('policy.json') or {}
        receipt=record.get('delegation')
        parent_lock=self._parent(receipt).control_lock() if receipt else nullcontext()
        with parent_lock, self.control_lock():
            grant=self.active(key)
            ledger=self.attempts()
            permit = grant['proposal'].get('response_contract_correction')
            repaired = {item['reservation'].get('replaces') for item in ledger.values()
                        if item['result'] and item['result']['status']=='completed'} if permit else set()
            unresolved = {name for name,item in ledger.items() if name not in repaired
                          and (not item['result'] or item['result']['status']!='completed')}
            require(unresolved == ({replaces} if replaces else set()), 'owner_policy_unresolved_attempt')
            if replaces:
                predecessor=ledger[replaces]
                previous_unit=predecessor['reservation']['unit']
                diagnostics=(predecessor['result'] or {}).get('diagnostics', {})
                receipt=diagnostics.get('decision_receipt', {})
                require(permit and predecessor['result'] and predecessor['result']['status']=='failed_or_uncertain'
                        and receipt.get('rule') in permit
                        and diagnostics.get('failure_type')=='local_validation_failed'
                        and not diagnostics.get('provider_response')
                        and {**previous_unit,'id':unit['id']}==unit
                        and (unit['id']=='correct-'+replaces
                             or ':' in replaces and unit['id'].split(':')[0]==replaces.split(':')[0])
                        and not predecessor['reservation'].get('replaces')
                        and not any(item['reservation'].get('replaces')==replaces for item in ledger.values())
                        and payload_hash!=predecessor['reservation']['payload_sha256'],
                        'owner_policy_unresolved_attempt')
            require(self.allows(grant['proposal'], unit) and unit['max_cost_usd']==0, 'owner_policy_scope_changed')
            require(unit.get('payload_sha256',payload_hash)==payload_hash,'owner_policy_scope_changed')
            require(unit['id'] not in ledger, 'owner_policy_exhausted')
            if grant['proposal'].get('mode') == 'development_scope' or permit or receipt:
                require(re.fullmatch(r'[a-f0-9]{64}', payload_hash) and all(
                    row['reservation']['payload_sha256'] != payload_hash for row in ledger.values()),
                    'owner_policy_replay')
            reservation=dict(policy_hash=digest(grant),unit=unit,payload_sha256=payload_hash,at=now())
            if replaces:
                reservation['replaces']=replaces
            self.write('reserve-'+digest(unit['id'])+'.json',reservation)
            return reservation

    def finish(self, reservation, status, *, diagnostics=None):
        result = dict(reservation_hash=digest(reservation), status=status, at=now())
        if diagnostics:
            result['diagnostics'] = diagnostics
        self.write('result-'+digest(reservation['unit']['id'])+'.json', result)
