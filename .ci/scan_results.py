"""Normalize bounded scanner evidence without exporting code or raw diagnostics."""
import json
import re

LEVELS = {'UNKNOWN': 0, 'INFO': 1, 'LOW': 2, 'MEDIUM': 3, 'HIGH': 4, 'CRITICAL': 5}


def unavailable(reason='Scanner output or execution is incomplete.'):
    return {'status': 'NOT VERIFIED', 'coverage': 'incomplete', 'severity': 'UNKNOWN',
            'finding_count': 0, 'rule_ids': [], 'summary': reason}


def summarized(findings, errors, secret_count, accepted_ids=()):
    enforced = any(f[2] for f in findings)
    severity = max((f[1] for f in findings), key=lambda value: LEVELS[value], default='UNKNOWN')
    result = {'status': 'FAIL' if enforced else 'NOT VERIFIED' if errors else 'PASS',
              'coverage': 'incomplete' if errors else 'complete', 'severity': severity,
              'finding_count': len(findings), 'secret_finding_count': secret_count, 'rule_ids': sorted({f[0] for f in findings})[:100],
              'summary': 'Applicable scanner findings exceed the enforcement threshold.' if enforced else
                         'Scanner coverage is incomplete; no clean-check claim.' if errors else
                         'Scanner completed; no findings exceeded the enforcement threshold.'}
    if accepted_ids:
        result['accepted_rule_ids'] = sorted(set(accepted_ids))[:100]
        result['summary'] += ' Accepted advisories were not enforced; see the accepted findings record.'
    return result


def normalize(kind, raw, exit_code, accepted=frozenset()):
    """`accepted` holds unexpired advisory IDs from the project's reviewed
    accepted findings record. Only dependency advisories (npm, pip-audit) can be
    accepted; code, configuration and secret findings are always enforced."""
    if not isinstance(raw, str) or len(raw) > 2_000_000:
        return unavailable()
    findings = []
    errors = False
    secret_count = 0
    accepted_ids = []
    if kind not in {'npm', 'pip-audit'}: accepted = frozenset()
    try:
        data = json.loads(raw)
        def add(identifier, severity, enforce=True):
            if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}', identifier):
                raise ValueError('invalid rule identity')
            severity = str(severity).upper()
            if severity not in LEVELS: raise ValueError('invalid severity')
            findings.append((identifier, severity, bool(enforce)))
        def accept(aliases):
            matched = sorted(accepted.intersection(aliases))
            if matched: accepted_ids.extend(matched)
            return bool(matched)
        if kind == 'bandit':
            if not isinstance(data, dict) or not isinstance(data.get('results'), list) or not isinstance(data.get('errors'), list): return unavailable()
            errors = bool(data['errors']) or exit_code not in {0, 1}
            metrics = data.get('metrics', {}).get('_totals', {})
            if not isinstance(metrics.get('loc'), (int, float)) or metrics['loc'] <= 0: errors = True
            for finding in data['results']:
                severity = finding['issue_severity'].upper()
                confidence = finding['issue_confidence'].upper()
                if not re.fullmatch(r'B[0-9]{3}', finding['test_id']) or confidence not in {'HIGH', 'MEDIUM', 'LOW'}: raise ValueError('invalid result')
                add(finding['test_id'], severity, severity in {'HIGH', 'CRITICAL'} and confidence == 'HIGH')
        elif kind == 'pip-audit':
            if not isinstance(data, dict) or not isinstance(data.get('dependencies'), list): return unavailable()
            errors = exit_code not in {0, 1} or not data['dependencies']
            for dependency in data['dependencies']:
                if dependency.get('skip_reason'): errors = True; continue
                if not isinstance(dependency.get('vulns'), list): raise ValueError('incomplete dependency')
                for finding in dependency['vulns']:
                    aliases = [finding['id'], *[a for a in finding.get('aliases', []) or [] if isinstance(a, str)]]
                    # The advisory format does not guarantee CVSS severity.
                    add(finding['id'], 'UNKNOWN', not accept(aliases))
        elif kind == 'npm':
            if not isinstance(data, dict) or not isinstance(data.get('vulnerabilities'), dict): return unavailable()
            errors = bool(data.get('error')) or exit_code not in {0, 1}
            for finding in data['vulnerabilities'].values():
                for advisory in finding.get('via', []):
                    if not isinstance(advisory, dict): continue
                    source = advisory.get('source')
                    if type(source) is not int or source <= 0: raise ValueError('invalid advisory')
                    severity = advisory.get('severity', finding.get('severity', 'UNKNOWN')).upper()
                    # npm names the medium level "moderate".
                    if severity == 'MODERATE': severity = 'MEDIUM'
                    url = advisory.get('url')
                    aliases = ['npm-' + str(source)] + ([url.rstrip('/').rsplit('/', 1)[-1]] if isinstance(url, str) else [])
                    add('npm-' + str(source), severity, severity in {'HIGH', 'CRITICAL'} and not accept(aliases))
        elif kind == 'trivy':
            if not isinstance(data, dict) or data.get('SchemaVersion') != 2 or not isinstance(data.get('Results'), list): return unavailable()
            errors = exit_code != 0
            for result in data.get('Results', []):
                for field, key in [('Vulnerabilities', 'VulnerabilityID'), ('Misconfigurations', 'ID'), ('Secrets', 'RuleID')]:
                    if field == 'Secrets': secret_count += len(result.get(field, []) or [])
                    for finding in result.get(field, []) or []:
                        severity = finding.get('Severity', 'UNKNOWN').upper()
                        add(finding[key], severity, field == 'Secrets' or severity in {'HIGH', 'CRITICAL'})
        elif kind == 'hadolint':
            if not isinstance(data, list): return unavailable()
            errors = exit_code not in {0, 1}
            for finding in data:
                level = finding['level']
                if level not in {'error', 'warning', 'info', 'style'}: raise ValueError('invalid lint level')
                add(finding['code'], {'error': 'HIGH', 'warning': 'MEDIUM', 'info': 'INFO', 'style': 'LOW'}[level], level == 'error')
        else:
            return unavailable('No reviewed structured-result adapter is configured.')
        if kind in {'bandit','pip-audit','npm','hadolint'} and exit_code == 1 and not findings: errors = True
        if kind == 'npm' and data['vulnerabilities'] and not findings: errors = True
        return summarized(findings, errors, secret_count, accepted_ids)
    except (ValueError, KeyError, TypeError, AttributeError):
        # A malformed later record cannot erase already validated findings.
        return summarized(findings, True, secret_count, accepted_ids)
