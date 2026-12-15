#!/usr/bin/env python3
"""Prepare only selected, hash-pinned tools inside an ephemeral CI directory."""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit
from urllib.request import urlopen
import zipfile


class BootstrapError(ValueError):
    pass


def require(value, message):
    if not value: raise BootstrapError(message)


def load_driver(directory):
    path = directory / 'project-validation.py'
    if not path.exists(): path = directory / 'validate_project.py'
    spec = importlib.util.spec_from_file_location('validation_driver', path)
    module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def clean_environment(directory):
    allowed = ('PATH', 'LANG', 'LC_ALL', 'CI', 'GITHUB_SHA', 'CI_COMMIT_SHA', 'GITHUB_ACTIONS', 'GITLAB_CI')
    env = {key:os.environ[key] for key in allowed if key in os.environ}
    home = directory / 'home';home.mkdir(mode=0o700, exist_ok=True)
    env.update(HOME=str(home), CI='true', PYTHONDONTWRITEBYTECODE='1', PIP_CONFIG_FILE=os.devnull,
               PIP_INDEX_URL='https://pypi.org/simple', PIP_NO_INPUT='1', PIP_DISABLE_PIP_VERSION_CHECK='1')
    return env


def validate_python_tools(path, pins):
    """Check all tool versions and wheel hashes against the shared Linux manifest."""
    manifest = path.with_name('python-tools-provenance.json')
    require(manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size <= 500_000,
            'a regular Python tool manifest is required beside the lock')
    data = json.loads(manifest.read_text())
    require(data['schema_version'] == 1 and data['platform'] == 'linux-x86_64'
            and data['source'] == 'https://pypi.org' and data['python'].startswith('3.12.'),
            'unsupported Python tool manifest')
    expected = {}
    for package in data['packages']:
        name = re.sub(r'[-_.]+', '-', package['name'].lower())
        pin = name + '==' + package['version']
        require(pin not in expected, 'duplicate Python tool package in manifest')
        expected[pin] = {wheel['sha256'] for wheel in package['compatible_wheels']}
    require(all(name + '==' + version in expected for name, version in data['roots'].items()),
            'Python tool versions disagree with manifest roots')
    require(len(pins) == len(expected) and dict(pins) == expected,
            'Python tool lock and manifest disagree on versions or wheel hashes')


def validate_lock(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 500_000, 'bounded regular dependency lock required')
    lines = path.read_text().replace('\\\n', ' ').splitlines()
    pins = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith('#'): continue
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[A-Za-z0-9_,.-]+\])?==[A-Za-z0-9_.+!-]+(?:\s+--hash=sha256:[0-9a-f]{64})+', line),
                'dependency lock must contain exact versions and SHA-256 only; no source builds, includes or alternate indexes')
        package, *hashes = line.split()
        pins.append((package, {value.split(':', 1)[1] for value in hashes}))
    require(pins, 'dependency lock is empty')
    if path.name == 'python-tools.lock':
        validate_python_tools(path, pins)
    if path.name == 'requirements.lock' and path.with_name('requirements.txt').is_file():
        locked = {package.lower() for package, _ in pins}
        for line in path.with_name('requirements.txt').read_text().splitlines():
            pin = line.partition('#')[0].strip().lower()
            require(not pin or pin in locked, 'requirements.txt and requirements.lock disagree on direct pins')
    return len(pins)


def selected_plan(root, directory):
    driver = load_driver(directory); stacks = driver.detect(root); paths = driver.files(root)
    assets = directory if (directory/'binary-tools.json').is_file() else directory.parent/'assets'
    manifest = json.loads((assets / 'binary-tools.json').read_text())
    require(manifest.get('schema_version') == 1 and manifest.get('platform') == 'linux-x86_64', 'unsupported tool manifest')
    prepared = manifest.get('prepared_for')
    if prepared is not None:
        # Documentation needs no validation files, so a first Markdown file never blocks a push.
        missing = sorted(set(stacks) - set(prepared) - {'docs'})
        require(not missing, 'validation files are not prepared for detected stack(s): ' + ', '.join(missing)
                + '; rerun project onboarding to add their validation files')
    tools = [item for item in manifest['tools'] if set(item['stacks']) & set(stacks)]
    locks = []
    if 'python' in stacks: locks.append(assets / 'python-tools.lock')
    if 'ansible' in stacks: locks.append(assets / 'ansible-tools.lock')
    for lock in locks: require(lock.is_file(), 'missing dependency lock ' + lock.name + '; rerun project onboarding to add it')
    project_locks = [Path(root) / path for path in paths if Path(path).name in {'requirements.lock', 'requirements-dev.lock'}]
    node_projects = []
    for path in paths:
        if Path(path).name == 'package.json':
            parent = Path(path).parent
            package = json.loads((Path(root) / path).read_text())
            declared = package.get('packageManager', '')
            manager = declared.split('@', 1)[0] if isinstance(declared, str) and declared.startswith(('npm@','pnpm@','yarn@')) else 'pnpm' if (Path(root)/parent/'pnpm-lock.yaml').is_file() else 'yarn' if (Path(root)/parent/'yarn.lock').is_file() else 'npm'
            lock_name = {'npm':'package-lock.json','pnpm':'pnpm-lock.yaml','yarn':'yarn.lock'}[manager]
            node_projects.append({'directory': str(parent), 'manager':manager, 'specification':declared, 'lock_name':lock_name, 'locked': (Path(root) / parent / lock_name).is_file()})
    requires_python = None
    declared_python_dependencies = any(Path(p).name == 'requirements.txt' for p in paths) or any(Path(p).name in {'uv.lock','poetry.lock','Pipfile.lock'} for p in paths)
    if 'pyproject.toml' in paths:
        import tomllib
        project = tomllib.loads((Path(root)/'pyproject.toml').read_text()).get('project', {})
        requires_python = project.get('requires-python')
        declared_python_dependencies |= bool(project.get('dependencies') or project.get('optional-dependencies'))
    return {'stacks':stacks, 'tools':tools, 'locks':locks, 'project_locks':project_locks, 'node_projects':node_projects, 'declared_python_dependencies':declared_python_dependencies, 'requires_python':requires_python}


def fetch_verified(url, expected, *, opener=urlopen):
    parsed = urlsplit(url)
    require(parsed.scheme == 'https' and parsed.hostname in {'github.com', 'nodejs.org', 'releases.hashicorp.com', 'get.helm.sh'}
            and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment,
            'tool archive must use an approved official release source')
    require(re.fullmatch(r'[0-9a-f]{64}', expected or ''), 'tool archive needs a pinned SHA-256')
    with opener(url, timeout=60) as response: data = response.read(100_000_001)
    require(len(data) <= 100_000_000 and hashlib.sha256(data).hexdigest() == expected, 'tool archive integrity could not be verified')
    return data


def install_archive(tool, data, directory):
    """Read exact regular members only; never execute archive content here."""
    target = directory / 'bin';target.mkdir(mode=0o700, exist_ok=True)
    fmt = tool['format']; member = tool['member']
    require(re.fullmatch(r'[a-z][a-z0-9-]*', tool['name']), 'invalid tool identity')
    require(not PurePosixPath(member).is_absolute() and '..' not in PurePosixPath(member).parts, 'unsafe archive member')
    if fmt == 'binary': payload = data
    elif fmt == 'zip':
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo(member)
            require(info.file_size <= 150_000_000 and not (info.external_attr >> 16) & 0o170000 == 0o120000, 'unsafe executable member')
            payload = archive.read(member)
    elif fmt == 'tar':
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as archive:
            info = archive.getmember(member)
            require(info.isfile() and info.size <= 200_000_000, 'unsafe executable member')
            payload = archive.extractfile(info).read()
    elif fmt == 'node-tar':
        prefix = member + '/';total = 0;count = 0
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as archive:
            for info in archive:
                if not (info.name == prefix + 'bin/node' or info.name.startswith(prefix + 'lib/node_modules/npm/') or info.name.startswith(prefix + 'lib/node_modules/corepack/')): continue
                relative = PurePosixPath(info.name.removeprefix(prefix))
                require(not relative.is_absolute() and '..' not in relative.parts, 'unsafe runtime member')
                if not info.isfile(): continue
                total += info.size;count += 1
                require(total <= 300_000_000 and count <= 10000, 'runtime archive exceeds bounded extraction')
                path = directory / 'node' / str(relative);path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(archive.extractfile(info).read());path.chmod(0o700 if info.mode & 0o111 else 0o600)
        executable = directory / 'node/bin/node';cli = directory / 'node/lib/node_modules/npm/bin/npm-cli.js'
        require(executable.is_file() and cli.is_file(), 'runtime archive lacks expected executables')
        (directory / 'node/bin/npm').symlink_to('../lib/node_modules/npm/bin/npm-cli.js')
        for command in ('corepack','pnpm','yarn'):
            target = directory / ('node/lib/node_modules/corepack/dist/' + command + '.js')
            if target.is_file(): (directory / ('node/bin/' + command)).symlink_to('../lib/node_modules/corepack/dist/' + command + '.js')
        return
    else: raise BootstrapError('unsupported verified archive format')
    path = target / tool['name'];path.write_bytes(payload);path.chmod(0o700)


def prepare(root, directory, resources, *, stage=None, run=subprocess.run, fetch=fetch_verified, system=None):
    plan = selected_plan(root, resources);env = clean_environment(directory);rows=[]
    actual = system or (sys.platform, platform.machine().lower(), sys.version_info[:2])
    require(actual[0] == 'linux' and actual[1] in {'x86_64', 'amd64'} and actual[2] == (3,12),
            'pinned bootstrap requires Python3.12 on Linux x86_64; use the supported runner or an explicitly reviewed alternative lock')
    interpreter = sys.executable
    def command(args, cwd=None):
        result = run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=600, check=False)
        require(result.returncode == 0, 'ephemeral dependency preparation failed; inspect approved lock and runner connectivity')
    if plan['locks'] or plan['project_locks']:
        for lock in plan['locks'] + plan['project_locks']: validate_lock(lock)
        environment = directory / 'python';command([sys.executable, '-m', 'venv', str(environment)])
        interpreter = str(environment / 'bin/python')
        args = [interpreter, '-m', 'pip', 'install', '--isolated', '--require-hashes', '--only-binary=:all:', '--no-cache-dir', '--index-url', 'https://pypi.org/simple']
        tool_args=list(args)
        for lock in plan['locks']: tool_args += ['-r',str(lock)]
        if plan['locks']: command(tool_args)
        if plan['requires_python']:
            require(isinstance(plan['requires_python'],str), 'Project Python runtime requirement is invalid')
            checked=run([interpreter,'-c','import sys; from packaging.specifiers import SpecifierSet; sys.exit(0 if SpecifierSet(sys.argv[1]).contains(sys.version.split()[0]) else 1)',plan['requires_python']],env=env,capture_output=True,text=True,timeout=30,check=False)
            require(checked.returncode==0, 'Project Python requirement does not match the pinned runtime; use a reviewed compatible profile')
        if plan['project_locks']:
            project_args=list(args)
            for lock in plan['project_locks']:project_args += ['-r',str(lock)]
            command(project_args)
        command([interpreter, '-m', 'pip', 'check'])
        env['PATH'] = str(environment / 'bin') + os.pathsep + env.get('PATH','')
        rows.append({'id':'bootstrap.python-locks','status':'PASS','summary':'Selected wheel-only hash locks installed in the ephemeral runner environment.'})
    report = os.environ.get('VALIDATION_TRIVY_REPORT')
    if stage in {'lint', 'test'}:
        # Only the security job runs the source scan.
        plan['tools'] = [tool for tool in plan['tools'] if tool['name'] != 'trivy']
    elif report:
        # The scanner job ran Trivy from its pinned image; release downloads can stall on some runners.
        env['VALIDATION_TRIVY_REPORT'] = str((Path(root) / report).resolve())
        plan['tools'] = [tool for tool in plan['tools'] if tool['name'] != 'trivy']
    for tool in plan['tools']:
        install_archive(tool, fetch(tool['url'], tool['sha256']), directory)
        rows.append({'id':'bootstrap.'+tool['name'],'status':'PASS','tool_version':tool['version'],'summary':'Official release bytes matched the pinned digest.'})
    env['PATH'] = os.pathsep.join([str(directory/'bin'),str(directory/'node/bin'),env.get('PATH','')])
    env.update(COREPACK_HOME=str(directory/'corepack'), COREPACK_DEFAULT_TO_LATEST='0', COREPACK_ENABLE_AUTO_PIN='0', COREPACK_ENABLE_PROJECT_SPEC='1', COREPACK_ENABLE_STRICT='1', YARN_ENABLE_SCRIPTS='false', NPM_CONFIG_ENGINE_STRICT='true')
    env['VALIDATION_PROJECT_DEPENDENCIES_READY'] = '0' if plan['declared_python_dependencies'] and not plan['project_locks'] else '1'
    node_readiness = {}
    for project in plan['node_projects']:
        directory_key = project['directory']
        node_readiness[directory_key] = '1'
        if not project['locked']:
            node_readiness[directory_key] = '0'
            rows.append({'id':'bootstrap.node-lock','status':'NOT VERIFIED','summary':'A package-lock.json integrity lock is required; no guessed dependency install performed.'});continue
        lock = Path(root) / project['directory'] / project['lock_name']
        require(not lock.is_symlink() and lock.stat().st_nlink == 1 and lock.stat().st_size <= 2_000_000, 'Node lock must be a bounded regular source file')
        if project['manager'] != 'npm':
            specification = project['specification']
            if not isinstance(specification,str) or not re.fullmatch(r'(pnpm|yarn)@[0-9]+\.[0-9]+\.[0-9]+\+sha(?:224|256|384|512)\.[0-9a-f]+',specification):
                node_readiness[directory_key] = '0'
                rows.append({'id':'bootstrap.node-manager','status':'NOT VERIFIED','summary':'Corepack packageManager needs an exact reviewed version and integrity hash; no latest manager was selected.'});continue
            require((directory/'node/bin/corepack').is_file(), 'pinned runtime does not contain the required package-manager adapter')
            flags = ['--frozen-lockfile','--ignore-scripts'] if project['manager']=='pnpm' or specification.startswith('yarn@1.') else ['--immutable','--mode=skip-build']
            command(['corepack',project['manager'],'install',*flags],cwd=Path(root)/project['directory'])
            rows.append({'id':'bootstrap.node-lock','status':'PASS','summary':'Exact integrity-bound package manager installed the existing frozen lock without lifecycle builds.'});continue
        require(not lock.is_symlink() and lock.stat().st_nlink == 1 and lock.stat().st_size <= 2_000_000, 'Node lock must be a bounded regular source file')
        data = json.loads(lock.read_text());packages=data.get('packages')
        require(type(data.get('lockfileVersion')) is int and data['lockfileVersion'] >= 2 and isinstance(packages,dict), 'supported Node integrity lock required')
        for name,package in packages.items():
            if not name or package.get('link'):continue
            require(isinstance(package.get('integrity'),str) and package['integrity'].startswith('sha512-')
                    and isinstance(package.get('resolved'),str) and package['resolved'].startswith('https://registry.npmjs.org/'), 'Node dependency lacks approved registry integrity metadata')
        command(['npm','ci','--ignore-scripts','--no-audit','--no-fund'],cwd=Path(root)/project['directory'])
        rows.append({'id':'bootstrap.node-lock','status':'PASS','summary':'Existing Node integrity lock installed without dependency lifecycle scripts.'})
    env['VALIDATION_NODE_DEPENDENCIES_READY_BY_DIRECTORY'] = json.dumps(node_readiness)
    env['VALIDATION_NODE_DEPENDENCIES_READY'] = '1' if all(value == '1' for value in node_readiness.values()) else '0'
    return interpreter,env,rows


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('root',nargs='?',default='.');parser.add_argument('--output',required=True);parser.add_argument('--apply',action='store_true')
    parser.add_argument('--stage',choices=('lint','test','security'),help='prepare for and run only the checks of one CI job');args=parser.parse_args(argv)
    resources=Path(__file__).resolve().parent;root=Path(args.root).resolve()
    if not args.apply:
        plan=selected_plan(root,resources);print(json.dumps({**plan,'locks':list(map(str,plan['locks'])),'project_locks':list(map(str,plan['project_locks']))},indent=2));return 0
    require(os.environ.get('GITHUB_ACTIONS')=='true' or os.environ.get('GITLAB_CI')=='true', 'bootstrap apply is restricted to an explicitly launched ephemeral CI job')
    with tempfile.TemporaryDirectory(prefix='validation-runner-') as name:
        directory=Path(name)
        try:
            lint_args = []
            if args.stage in {None, 'lint'}:
                try:
                    lint_files = load_driver(resources).committed_lint_files(root, os.environ)
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                    raise BootstrapError('Cannot determine the committed lint scope; check the CI event and fetched Git history.') from error
                scope = directory / 'lint-files.json'
                scope.write_text(json.dumps(lint_files))
                lint_args = ['--lint-files', str(scope)]
            interpreter,env,rows=prepare(root,directory,resources,stage=args.stage)
            driver=resources/'project-validation.py'
            result=subprocess.run([interpreter,'-B',str(driver),str(root),'--output',args.output,*(['--stage',args.stage] if args.stage else []),*lint_args],env=env,timeout=1200,check=False)
            report=json.loads(Path(args.output).read_text());report['bootstrap']=rows
            Path(args.output).write_text(json.dumps(report,indent=2)+'\n')
            return result.returncode or (2 if any(row['status']=='NOT VERIFIED' for row in rows) else 0)
        except (BootstrapError,OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError) as error:
            message=str(error) if isinstance(error,BootstrapError) else 'Pinned ephemeral bootstrap unavailable; no application defect or successful scan inferred.'
            Path(args.output).write_text(json.dumps({'schema_version':1,'checks':[],'bootstrap':[{'status':'NOT VERIFIED','summary':message}]},indent=2)+'\n')
            return 2


if __name__=='__main__':
    try:raise SystemExit(main())
    except BootstrapError as error:print('error: '+str(error),file=sys.stderr);raise SystemExit(2)
