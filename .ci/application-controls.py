#!/usr/bin/env python3
"""Select application controls and summarize explicitly reviewed source evidence."""
import json
from pathlib import Path
import re

STATES = {'PASS', 'FAIL', 'NOT VERIFIED', 'NOT APPLICABLE'}


def assess(catalog, features, observations, revision):
    if not isinstance(features, dict) or any(type(v) is not bool for v in features.values()):
        raise ValueError('features must explicitly map implemented application capabilities to booleans')
    if not isinstance(observations, list): raise ValueError('observations must be a list')
    by_id = {}
    for observation in observations:
        if not isinstance(observation, dict) or observation.get('id') in by_id: raise ValueError('invalid or duplicate observation')
        if observation.get('id') not in {c['id'] for c in catalog['controls']}: raise ValueError('unknown application control')
        by_id[observation['id']] = observation
    result = []
    for control in catalog['controls']:
        row = {'id': control['id'], 'standard': catalog['standard'], 'version': catalog['version'], 'method': control['method']}
        applicable = features.get(control['feature'])
        observed = by_id.get(control['id'], {})
        if applicable is False:
            row.update(status='NOT APPLICABLE', rationale='The application does not implement this feature.')
        elif applicable is None:
            row.update(status='NOT VERIFIED', rationale='Application feature applicability has not been established.')
        elif (observed.get('status') in {'PASS', 'FAIL'} and observed.get('revision') == revision
              and isinstance(revision, str) and re.fullmatch(r'[0-9a-f]{40}', revision)
              and observed.get('reviewed') is True and isinstance(observed.get('evidence_id'), str)
              and re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,99}', observed['evidence_id'])):
            row.update(status=observed['status'], rationale='Reviewed application evidence is bound to the selected revision.', evidence_id=observed['evidence_id'])
        else:
            row.update(status='NOT VERIFIED', rationale='Current reviewed evidence is missing or incomplete; no violation inferred.')
        result.append(row)
    return result


def permissions_for(verified_claims, group_roles, role_permissions):
    """Synthetic authorization pattern: caller supplies already-verified claims only.

    Production authentication must verify signature, issuer, audience, validity
    and required claims before invoking this application permission mapper.
    Recompute for each request; do not retain a removed role in a session cache.
    """
    if not isinstance(verified_claims, dict) or verified_claims.get('authenticated') is not True:
        return frozenset()
    groups = verified_claims.get('groups')
    if not isinstance(groups, list) or any(not isinstance(g, str) for g in groups): return frozenset()
    return frozenset(permission for group in groups for role in group_roles.get(group, ())
                     for permission in role_permissions.get(role, ()))
