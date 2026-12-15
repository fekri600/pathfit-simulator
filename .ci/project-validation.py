#!/usr/bin/env python3
"""Runtime-adaptive project validation. No deployment or provider writes."""
import argparse
import ast
import datetime
import json
import importlib.util
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

IGNORED = {'.git', '.venv', 'venv', 'node_modules', '.terraform', 'dist', 'build', '__pycache__'}

MANAGED_HELPERS = {'.ci/project-validation.py', '.ci/application-controls.py', '.ci/bootstrap_validation.py', '.ci/scan_results.py', '.ci/container_checks.py', '.ci/check_naming.py', 'scripts/request-project-docs.py', 'scripts/publish-project-docs.py'}


def files(root):
    root = Path(root).resolve()
    paths = []
    # Track source intent, including tracked files inside ordinarily ignored folders.
    # Local installation records follow the repository's existing exclusions.
    try:
        listed = subprocess.run(['git','ls-files','--cached','--others','--exclude-standard','-z'],cwd=root,
                                capture_output=True,timeout=30,check=False)
        if listed.returncode == 0:
            for relative in sorted({os.fsdecode(p) for p in listed.stdout.split(b'\0') if p}):
                path = root / relative
                if not path.resolve().is_relative_to(root) or any(p.is_symlink() for p in [path,*path.parents] if p.is_relative_to(root)): continue
                if path.is_file() and path.stat().st_size <= 2_000_000: paths.append(relative)
            return paths
    except (OSError,subprocess.SubprocessError): pass
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED and not (Path(directory) / d).is_symlink())
        for name in sorted(names):
            path = Path(directory) / name
            if not path.is_symlink() and path.is_file() and path.stat().st_size <= 2_000_000:
                paths.append(path.relative_to(root).as_posix())
    return paths


def detect(root):
    root = Path(root)
    paths = [p for p in files(root) if p not in MANAGED_HELPERS]
    stacks = set()
    python_manifests = {'pyproject.toml', 'requirements.txt', 'requirements.lock',
                        'requirements-dev.lock', 'setup.py', 'setup.cfg', 'Pipfile',
                        'Pipfile.lock', 'poetry.lock', 'uv.lock'}
    if any(p.endswith('.py') or Path(p).name in python_manifests for p in paths): stacks.add('python')
    if any(Path(p).name == 'package.json' for p in paths): stacks.add('node')
    if any(p.endswith(('.tf', '.tf.json')) for p in paths): stacks.add('terraform')
    if any(Path(p).name.startswith('Dockerfile') for p in paths): stacks.add('container')
    if any(Path(p).name == 'Chart.yaml' for p in paths): stacks.add('helm')
    if any(Path(p).name in {'ansible.cfg', 'requirements.yml'} or '/playbooks/' in '/' + p for p in paths): stacks.add('ansible')
    if any(p.endswith('.md') for p in paths): stacks.add('docs')
    for p in paths:
        if p.endswith(('.yml', '.yaml')) and Path(p).name != 'Chart.yaml':
            text = (root / p).read_text(errors='replace')
            if re.search(r'^apiVersion:\s*\S+', text, re.M) and re.search(r'^kind:\s*\S+', text, re.M): stacks.add('kubernetes')
    return sorted(stacks)


STAGES = ('lint', 'test', 'security')

NODE_SUFFIXES = {'.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'}
ESLINT_OPTIONS = {'--config', '-c', '--ext', '--ignore-path', '--ignore-pattern',
                  '--max-warnings', '--format', '-f', '--rule', '--parser'}
ESLINT_SWITCHES = {'--quiet', '--no-ignore', '--no-warn-ignored',
                   '--report-unused-disable-directives', '--no-error-on-unmatched-pattern'}


def committed_lint_files(root, env):
    """Resolve the hosted change against the exact commit being validated."""
    def git(*args):
        return subprocess.run(['git', '-c', f'safe.directory={root}', *args], cwd=root,
                              capture_output=True, check=True, timeout=30).stdout

    def names(result):
        return [os.fsdecode(path) for path in result.split(b'\0') if path]

    def commit(value):
        if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', value or ''):
            raise ValueError('Expected a full commit revision from the CI event.')
        return git('rev-parse', '--verify', value + '^{commit}').decode('ascii').strip()

    rewritten = False
    if env.get('GITHUB_ACTIONS') == 'true':
        event = json.loads(Path(env['GITHUB_EVENT_PATH']).read_text())
        source = env.get('GITHUB_EVENT_NAME')
        head = env.get('GITHUB_SHA')
        default = event.get('repository', {}).get('default_branch')
        branch = env.get('GITHUB_REF_NAME')
        if env.get('GITHUB_REF_TYPE') == 'tag':
            return []
        if source == 'pull_request':
            # Compare the pull request merge commit with the target branch tip.
            base = git('rev-parse', '--verify', 'HEAD^1').decode('ascii').strip()
        elif source == 'push':
            base = event.get('before')
            rewritten = event.get('forced') and branch != default
        else:
            raise ValueError('The CI event has no supported commit range for lint.')
    elif env.get('GITLAB_CI') == 'true':
        source = env.get('CI_PIPELINE_SOURCE')
        head = env.get('CI_COMMIT_SHA')
        default = env.get('CI_DEFAULT_BRANCH')
        branch = env.get('CI_COMMIT_BRANCH')
        if env.get('CI_COMMIT_TAG'):
            return []
        if source == 'merge_request_event':
            base = env.get('CI_MERGE_REQUEST_DIFF_BASE_SHA')
        elif source == 'push':
            base = env.get('CI_COMMIT_BEFORE_SHA')
        else:
            raise ValueError('The CI event has no supported commit range for lint.')
    else:
        raise ValueError('Commit-scoped lint requires a supported CI event.')

    head = commit(head)
    if git('rev-parse', 'HEAD').decode('ascii').strip() != head:
        raise ValueError('The CI checkout does not match the lint commit.')
    if source == 'push' and (rewritten or re.fullmatch(r'0{40}|0{64}', base or '')):
        if not default or not branch:
            raise ValueError('The push has no default-branch context.')
        if branch == default:
            return names(git('ls-tree', '-r', '--name-only', '-z', head))
        ref = 'refs/remotes/origin/' + default
        git('check-ref-format', ref)
        base = git('merge-base', ref, head).decode('ascii').strip()
    source_head = env.get('CI_MERGE_REQUEST_SOURCE_BRANCH_SHA') if source == 'merge_request_event' else None
    return names(git('diff', '--no-ext-diff', '--no-renames', '--name-only',
                     '--diff-filter=ACMT', '-z', commit(base), commit(source_head) if source_head else head, '--'))


def scoped_node_lint(manager, scripts, paths):
    """Recognize simple ESLint scripts or use the component's explicit file entry point."""
    if isinstance(scripts.get('lint:files'), str):
        separator = ['--'] if manager == 'npm' else []
        return [manager, 'run', 'lint:files', *separator, *paths]
    try:
        executable, *arguments = shlex.split(scripts['lint'])
    except (ValueError, KeyError):
        return None
    if executable != 'eslint':
        return None
    options = []
    while arguments:
        arg = arguments.pop(0)
        if arg in {'.', './'}:
            continue
        option, separator, value = arg.partition('=')
        if option in ESLINT_OPTIONS:
            if not separator:
                if not arguments or arguments[0].startswith('-'):
                    return None
                value = arguments.pop(0)
            options.extend((option, value))
        elif arg in ESLINT_SWITCHES:
            options.append(arg)
        else:
            return None
    prefix = ['npm', 'exec', '--offline', '--'] if manager == 'npm' else [manager, 'exec']
    return [*prefix, 'eslint', *options, *paths]


def stage_of(check):
    """The CI job that runs a check.

    security: the source scan, SAST, dependency audits, container image builds and
    scans, and reviewed security records. test: unit tests, builds and checks that
    need the whole project. lint: file-oriented syntax, format and link checks."""
    if check['category'] in {'security', 'container', 'reviewed-security-evidence'}: return 'security'
    if check['category'] in {'coverage', 'project'} or check['id'] == 'python.tests' or check['id'].startswith(('node.test.', 'node.build.')):
        return 'test'
    return 'lint'


def plan(root, stage=None, lint_files=None):
    root = Path(root).resolve()
    paths = files(root)
    scope = None if lint_files is None else set(lint_files)
    def in_scope(path):
        return scope is None or path in scope

    checks = []
    def add(identifier, command, cwd='.', category='validation', adapter=None):
        checks.append({'id': identifier, 'command': command, 'cwd': cwd, 'category': category, 'adapter': adapter})
    managed = ['./' + p for p in paths if p in MANAGED_HELPERS and in_scope(p)]
    if managed: add('ci.helpers.syntax', [sys.executable, '-m', 'py_compile', *managed])
    paths = [p for p in paths if p not in MANAGED_HELPERS]
    stacks = detect(root)
    if 'python' in stacks:
        sources = ['./' + p for p in paths if p.endswith('.py')]
        lint_sources = ['./' + p for p in paths if p.endswith('.py') and in_scope(p)]
        if lint_sources: add('python.syntax', [sys.executable, '-m', 'py_compile', *lint_sources])
        if any(Path(p).name.startswith('test_') and p.endswith('.py') for p in paths): add('python.tests', [sys.executable, '-m', 'pytest', '-q'])
        elif sources:
            checks.append({'id':'python.tests-missing','command':None,'cwd':'.','category':'coverage','required':False})
        pyproject = (root / 'pyproject.toml').read_text() if 'pyproject.toml' in paths else ''
        if any(Path(p).name in {'ruff.toml', '.ruff.toml'} for p in paths) or '[tool.ruff' in pyproject:
            if scope is None or lint_sources:
                add('python.lint', ['ruff', 'check', '--output-format=concise', *(['.'] if scope is None else ['--force-exclude', *lint_sources])])
        # -q: above 50 files bandit draws a progress bar on stdout, which breaks the JSON report; findings are unchanged.
        if sources: add('python.sast', ['bandit', '-q', '-r', '.', '-x', '.venv,venv,tests', '-f', 'json'], category='security', adapter='bandit')
        for p in paths:
            if Path(p).name in {'requirements.lock', 'requirements-dev.lock'}: add('python.dependencies.' + p, ['pip-audit', '--disable-pip', '--no-deps', '--require-hashes', '-r', Path(p).name, '--format=json'], str(Path(p).parent), 'security', 'pip-audit')
    package_dirs = {Path(p).parent for p in paths if Path(p).name == 'package.json'}
    for p in paths:
        if Path(p).name == 'package.json':
            directory = Path(p).parent
            try: package = json.loads((root / p).read_text())
            except (ValueError, OSError):
                if in_scope(p):
                    add('node.manifest.' + p, [sys.executable, '-m', 'json.tool', 'package.json'], str(directory))
                continue
            scripts = package.get('scripts', {})
            if not isinstance(scripts, dict):
                continue
            manager = 'pnpm' if (root / directory / 'pnpm-lock.yaml').is_file() else 'yarn' if (root / directory / 'yarn.lock').is_file() else 'npm'
            for name in ('typecheck', 'test', 'build'):
                if isinstance(scripts.get(name), str):
                    add('node.' + name + '.' + p, [manager, 'run', name], str(directory), category='project')
            if isinstance(scripts.get('lint'), str) and scope is None:
                add('node.lint.' + p, [manager, 'run', 'lint'], str(directory))
            elif scope is not None and any(isinstance(scripts.get(key), str) for key in ('lint', 'lint:files')):
                targets = []
                for path in paths:
                    file = Path(path)
                    if not in_scope(path) or (file.suffix not in NODE_SUFFIXES and not isinstance(scripts.get('lint:files'), str)):
                        continue
                    owner = next((parent for parent in file.parents if parent in package_dirs), None)
                    if owner == directory:
                        targets.append('./' + file.relative_to(directory).as_posix())
                if targets:
                    add('node.lint.' + p, scoped_node_lint(manager, scripts, targets), str(directory))
            if (root / directory / 'package-lock.json').is_file(): add('node.dependencies.' + p, ['npm', 'audit', '--audit-level=high', '--json'], str(directory), 'security', 'npm')
    for directory in sorted({str(Path(p).parent) for p in paths if p.endswith(('.tf', '.tf.json'))}):
        if scope is None:
            add('terraform.fmt.' + directory, ['terraform', 'fmt', '-check'], directory)
        else:
            for path in paths:
                if in_scope(path) and path.endswith(('.tf', '.tfvars')) and Path(path).parent == Path(directory):
                    add('terraform.fmt.' + path, ['terraform', 'fmt', '-check', './' + Path(path).name], directory)
        add('terraform.init.' + directory, ['terraform', 'init', '-backend=false', '-input=false', '-lockfile=readonly'], directory, category='project')
        add('terraform.validate.' + directory, ['terraform', 'validate', '-no-color'], directory, category='project')
    for p in paths:
        if Path(p).name.startswith('Dockerfile'):
            add('container.lint.' + p, ['hadolint', '--format', 'json', p], category='security', adapter='hadolint')
            add('container.build.' + p, None, category='container')
        if Path(p).name == 'Chart.yaml': add('helm.lint.' + p, ['helm', 'lint', str(Path(p).parent)], category='project')
        if in_scope(p) and p.endswith(('.yaml', '.yml')):
            text = (root / p).read_text(errors='replace')
            if '{{' not in text and re.search(r'^apiVersion:', text, re.M) and re.search(r'^kind:', text, re.M): add('kubernetes.schema.' + p, ['kubeconform', '-strict', p])
    if 'ansible' in stacks: add('ansible.lint', ['ansible-lint', '--offline'], category='project')
    if 'docs' in stacks and any(in_scope(p) and p.endswith('.md') for p in paths): add('docs.links', None)
    add('security.literal-credentials', None, category='security')
    if set(stacks) - {'docs'}:
        checks.insert(0, {'id':'security.source-scan','command':['trivy','fs','--scanners','vuln,secret,misconfig','--format','json','--exit-code','0','--skip-dirs','.git','--skip-dirs','node_modules','--skip-dirs','.venv','.'], 'cwd':'.','category':'security','adapter':'trivy'})
    if stage: checks = [check for check in checks if stage_of(check) == stage]
    return {'stacks': stacks, 'stage': stage or 'all', 'checks': checks}


def local_check(root, identifier, lint_files=None):
    paths = files(root)
    if identifier.startswith('node.lint.'):
        return 'NOT VERIFIED', 'The lint script requires an explicit lint:files entry point that accepts paths.'
    if identifier == 'docs.links':
        scope = None if lint_files is None else set(lint_files)
        for p in paths:
            if (scope is not None and p not in scope) or not p.endswith('.md') or Path(p).parts[:2] == ('docs', 'templates'): continue
            for target in re.findall(r'\[[^\]]*\]\(([^ )]+)', (root / p).read_text(errors='replace')):
                if target.startswith(('http:', 'https:', 'mailto:', '#')): continue
                clean = target.split('#')[0]
                resolved = (root / p).parent / clean
                if not resolved.resolve().is_relative_to(root.resolve()) or not resolved.exists(): return 'FAIL', 'A local documentation link is missing or escapes the repository.'
        return 'PASS', 'Local Markdown targets exist; external links were not requested.'
    if identifier == 'python.tests-missing': return 'NOT VERIFIED', 'No project tests were found; this is a nonblocking coverage gap, not a vulnerability.'
    if identifier != 'security.literal-credentials': return 'NOT VERIFIED', 'No local check adapter is configured.'
    count = 0
    for p in paths:
        if not p.endswith('.py'): continue
        try: tree = ast.parse((root / p).read_text())
        except (SyntaxError, UnicodeError): continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                names = [t.id.lower() for t in node.targets if isinstance(t, ast.Name)]
                if any(n in {'password', 'api_key', 'access_token'} for n in names) and node.value.value and node.value.value not in {'placeholder', 'REDACTED'}: count += 1
    return ('FAIL', 'Literal authentication material requires source review.') if count else ('PASS', 'No matching Python literal authentication assignments; finite check only.')


def helper(name):
    path = Path(__file__).resolve().with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('_project_' + name, path)
    module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def tool_version(tool, run):
    if tool == sys.executable: return sys.version.split()[0]
    command = {'helm':['helm','version','--short'], 'terraform':['terraform','version'],
               'kubeconform':['kubeconform','-v']}.get(tool,[tool,'--version'])
    try:
        result=run(command,capture_output=True,text=True,timeout=15,check=False)
        raw=getattr(result,'stdout','')
        match=re.search(r'(?<![0-9])v?([0-9]+\.[0-9]+\.[0-9]+)',raw[:4000]) if isinstance(raw,str) else None
        return match[1] if result.returncode==0 and match else 'NOT VERIFIED'
    except (OSError,subprocess.SubprocessError): return 'NOT VERIFIED'


def source_scan_report(path):
    report = Path(path)
    if report.is_symlink() or not report.is_file() or report.stat().st_size > 50_000_000:
        return {'status': 'NOT VERIFIED', 'summary': 'The source scan report from the scanner job is missing; no finding inferred.'}
    text = report.read_text(errors='replace')
    try: version = json.loads(text).get('Trivy', {}).get('Version')
    except (ValueError, AttributeError): version = None
    row = {'tool': 'trivy', 'tool_version': version if isinstance(version, str) else 'NOT VERIFIED', 'exit_code': 0}
    row.update(helper('scan_results').normalize('trivy', text, 0))
    return row


ACCEPTED_FINDINGS = '.security/accepted-findings.json'
ACCEPTED_ID = re.compile(r'(GHSA(-[23456789cfghjmpqrvwx]{4}){3}|PYSEC-[0-9]{4}-[0-9]{1,7}|npm-[1-9][0-9]{0,9})')
ACCEPTED_DAYS = 90


def accepted_findings(root, today=None):
    """Read the project's reviewed record of accepted dependency advisories.

    Returns the unexpired advisory IDs and a check row, or no row when the
    project has no record. Each entry names the advisory, the reason, who
    approved it, the approval date and an expiry at most 90 days later. An
    invalid or expired entry fails the check, so the record cannot go stale."""
    path = Path(root) / ACCEPTED_FINDINGS
    if not path.exists() and not path.is_symlink(): return frozenset(), None
    row = {'id': 'security.accepted-findings', 'category': 'security', 'required': True, 'tool': 'built-in',
           'tool_version': sys.version.split()[0], 'severity': 'NOT VERIFIED', 'owner': 'application',
           'evidence_source': 'reviewed source record'}
    today = today or datetime.date.today()
    accepted, problems = set(), []
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 100_000: raise ValueError
        data = json.loads(path.read_text())
        if data.get('schema_version') != 1 or not isinstance(data.get('findings'), list): raise ValueError
        for number, entry in enumerate(data['findings'], 1):
            try:
                if not ACCEPTED_ID.fullmatch(entry['id']): raise ValueError
                if not all(isinstance(entry[k], str) and entry[k].strip() for k in ('reason', 'approved_by')): raise ValueError
                approved = datetime.date.fromisoformat(entry['approved'])
                expires = datetime.date.fromisoformat(entry['expires'])
                if not approved <= today or not approved < expires <= approved + datetime.timedelta(days=ACCEPTED_DAYS): raise ValueError
            except (KeyError, TypeError, ValueError):
                problems.append(f'entry {number} is incomplete or its dates are invalid'); continue
            if expires <= today: problems.append(f'{entry["id"]} expired on {expires}; remove or renew it')
            else: accepted.add(entry['id'])
    except (OSError, ValueError, AttributeError):
        row.update(status='FAIL', summary=f'{ACCEPTED_FINDINGS} is not a valid accepted findings record.')
        return frozenset(), row
    row.update(status='FAIL' if problems else 'PASS',
               summary='; '.join(problems) + '.' if problems else
               f'{len(accepted)} accepted dependency advisories, each with an approval and expiry date.',
               rule_ids=sorted(accepted))
    return frozenset(accepted), row


def log_failure_locations(identifier, result):
    """Show failing test names and source locations without copying code or scanner output."""
    patterns = {
        'python.tests': r'^(?:FAILED|ERROR) ([\w./-]+\.py(?:::\w+)*)',
        'python.lint': r'^([\w./-]+\.py:\d+:\d+: [A-Z]+\d+)',
        'python.syntax': r'^[ \t]*File ("[\w./-]+\.py", line \d+)',
    }
    patterns['ci.helpers.syntax'] = patterns['python.syntax']
    if identifier not in patterns:
        return
    output = (result.stdout or '') + '\n' + (result.stderr or '')
    for location in re.findall(patterns[identifier], output, re.MULTILINE)[:20]:
        print(f'{identifier} failed at {location[:240]}', file=sys.stderr)


def run_checks(root, *, stage=None, lint_files=None, run=subprocess.run, which=shutil.which, today=None):
    root = Path(root).resolve()
    selected = plan(root, stage, lint_files)
    security = stage in {None, 'security'}
    accepted, accepted_row = accepted_findings(root, today)
    rows = [accepted_row] if accepted_row and security else []
    source_clear = False
    versions = {}
    for check in selected['checks']:
        row = {k: check[k] for k in ('id', 'category')}
        row['required'] = check.get('required', True)
        row.update(tool=Path(check['command'][0]).name if check['command'] else 'built-in', tool_version=sys.version.split()[0] if check['command'] and check['command'][0] == sys.executable else 'NOT VERIFIED', severity='NOT VERIFIED', owner='application', evidence_source='current checkout')
        if check['category'] == 'container':
            row.update(helper('container_checks').build_and_scan(root, check['id'].removeprefix('container.build.'), source_clear=source_clear, run=run, which=which))
        elif check['command'] is None:
            row['status'], row['summary'] = local_check(root, check['id'], lint_files)
        elif check['id'] == 'security.source-scan' and os.environ.get('VALIDATION_TRIVY_REPORT'):
            # A separate job ran the same scan from the pinned scanner image; its
            # report is judged here exactly as a scan run in this job would be.
            row.update(source_scan_report(os.environ['VALIDATION_TRIVY_REPORT']))
            source_clear = row['status'] == 'PASS' and row.get('secret_finding_count', 0) == 0
        elif (check['id'] == 'python.tests' and os.environ.get('VALIDATION_PROJECT_DEPENDENCIES_READY') == '0'):
            row.update(status='NOT VERIFIED', summary='Application dependencies lack a supported reviewed hash lock; tests were not guessed.')
        elif (check['id'].startswith('node.') and
              (json.loads(os.environ.get('VALIDATION_NODE_DEPENDENCIES_READY_BY_DIRECTORY', '{}')).get(
                  check['cwd'], os.environ.get('VALIDATION_NODE_DEPENDENCIES_READY', '1')) == '0')):
            row.update(status='NOT VERIFIED', summary='Node package-manager integrity or frozen dependency preparation is incomplete.')
        elif (which(check['command'][0]) is None
              or check['command'][1:3] == ['-m', 'pytest'] and importlib.util.find_spec('pytest') is None):
            row.update(status='NOT VERIFIED', summary='Required tool unavailable in the approved runner image.')
        else:
            try:
                tool=check['command'][0]
                if tool not in versions: versions[tool]=tool_version(tool,run)
                row['tool_version']=versions[tool]
                with tempfile.TemporaryDirectory(prefix='project-validation-') as temporary:
                    env = dict(os.environ, CI='true', PYTHONPYCACHEPREFIX=temporary, PYTHONDONTWRITEBYTECODE='1')
                    result = run(check['command'], cwd=root / check['cwd'], env=env, capture_output=True, text=True, timeout=600, check=False)
                # Never copy raw tool output, snippets or matched values into summaries.
                if check.get('adapter'):
                    row.update(helper('scan_results').normalize(check['adapter'], getattr(result, 'stdout', ''), result.returncode, accepted))
                else:
                    if result.returncode and check['category'] != 'security':
                        log_failure_locations(check['id'], result)
                    row.update(status='PASS' if result.returncode == 0 else 'NOT VERIFIED' if check['category'] == 'security' or result.returncode in {4,5,127} else 'FAIL',
                               summary='Configured check completed.' if result.returncode == 0 else 'Configured validation failed; inspect authorized source-host output.')
                row['exit_code'] = result.returncode
                if check['id'] == 'security.source-scan':
                    source_clear = row['status'] == 'PASS' and row.get('secret_finding_count', 0) == 0
            except (OSError, subprocess.SubprocessError): row.update(status='NOT VERIFIED', summary='Check unavailable or timed out; no finding inferred.')
        rows.append(row)
    profile = root / '.security/application.json'
    catalog_path = root / '.security/controls.json'
    evaluator = root / '.ci/application-controls.py'
    if security and profile.is_file() and catalog_path.is_file() and evaluator.is_file():
        try:
            if any(p.is_symlink() for p in (profile, catalog_path, evaluator)):
                raise ValueError('linked security metadata')
            data = json.loads(profile.read_text())
            catalog = json.loads(catalog_path.read_text())
            spec = importlib.util.spec_from_file_location('application_controls', evaluator)
            controls = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(controls)
            revision = os.environ.get('GITHUB_SHA') or os.environ.get('CI_COMMIT_SHA')
            rows.extend(dict(row, category='reviewed-security-evidence', tool='control evaluator',
                             tool_version='1', required=False, owner='application', evidence_source='reviewed source record')
                        for row in controls.assess(catalog, data.get('features', {}), data.get('outcomes', []), revision))
        except (OSError, ValueError, KeyError, TypeError, ImportError):
            rows.append({'id': 'security.control-evidence', 'category': 'reviewed-security-evidence',
                         'status': 'NOT VERIFIED', 'summary': 'Application control evidence could not be evaluated.'})
    return {'schema_version': 1, 'stacks': selected['stacks'], 'stage': selected['stage'], 'checks': rows,
            'revision': os.environ.get('GITHUB_SHA') or os.environ.get('CI_COMMIT_SHA') or 'NOT VERIFIED',
            'coverage': 'Selected automated checks only; no whole-application compliance claim.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', nargs='?', default='.')
    parser.add_argument('--plan', action='store_true')
    parser.add_argument('--stage', choices=STAGES, help='run only the checks of one CI job; all checks when omitted')
    parser.add_argument('--output')
    parser.add_argument('--lint-files', type=Path, help='JSON list of committed paths selected by the CI bootstrap')
    args = parser.parse_args(argv)
    lint_files = None
    if args.lint_files is not None:
        lint_files = json.loads(args.lint_files.read_text())
        if not isinstance(lint_files, list) or any(not isinstance(path, str) for path in lint_files):
            parser.error('Expected a JSON array of committed file paths.')
    result = (plan(args.root, args.stage, lint_files) if args.plan else
              run_checks(args.root, stage=args.stage, lint_files=lint_files))
    text = json.dumps(result, indent=2) + '\n'
    if args.output: Path(args.output).write_text(text)
    else: print(text, end='')
    if args.plan: return 0
    if any(row['status'] == 'FAIL' for row in result['checks']): return 1
    return 2 if any(row['status'] == 'NOT VERIFIED' and row.get('required', True) for row in result['checks']) else 0


if __name__ == '__main__': raise SystemExit(main())
