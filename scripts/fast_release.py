#!/usr/bin/env python3
"""Candidate-first releases. Called only by trusted default-branch workflows."""
import argparse
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tarfile
from urllib.parse import urlencode
from zoneinfo import ZoneInfo


def require(test, message):
    if not test:
        raise ValueError(message)


def run(*args, cwd=None):
    return subprocess.check_output(args, text=True, cwd=cwd).strip()


def api(path, method='GET', data=None, missing=False):
    args = ['gh', 'api', f'repos/{os.environ["GITHUB_REPOSITORY"]}' + (f'/{path}' if path else ''), '--method', method]
    if data is not None:
        args += ['--input', '-']
    result = subprocess.run(args, input=json.dumps(data) if data is not None else None, text=True, capture_output=True)
    if missing and result.returncode and 'HTTP 404' in result.stderr:
        return None
    require(result.returncode == 0, result.stderr)
    return json.loads(result.stdout) if result.stdout.strip() else None


def get_file(path, ref):
    item = api(f'contents/{path}?ref={ref}', missing=True)
    return base64.b64decode(item['content']) if item else None


def state():
    raw = get_file('.release-state.json', 'release-state')
    return json.loads(raw) if raw else None


def policy(product):
    """Use only settings from the trusted workflow. Never read PR configuration."""
    settings = json.loads(os.environ['RELEASE_POLICY'])
    require(settings['repository'] == os.environ['GITHUB_REPOSITORY'] and
            settings['product'] == product and re.fullmatch(r'[A-Za-z0-9_-]+', product),
            'Unexpected product or repository')
    require(settings['archive'] in ('sparkle-zip', 'binary-tar') and
            re.fullmatch(r'(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:[.]plist)?', settings['version_file']),
            'Invalid archive or version file')
    return settings


def sparkle(product):
    return policy(product)['archive'] == 'sparkle-zip'


def asset_name(meta):
    extension = 'zip' if sparkle(meta['product']) else 'tar.gz'
    return f'{meta["product"]}-{meta["version"]}.{extension}'


def eligible(pr, default, sha, branch):
    repo = os.environ['GITHUB_REPOSITORY']
    return (pr['state'] == 'open' and not pr['draft']
            and pr['base']['repo']['full_name'] == repo and pr['base']['ref'] == default
            and (pr['head']['repo'] or {}).get('full_name') == repo
            and pr['head']['sha'] == sha and pr['head']['ref'] == branch
            and not branch.startswith('release/auto-')
            and any(label['name'] == 'release' for label in pr['labels']))


def release_request(event, default):
    """Use GitHub's run identity and live PR data, never PR files or artifacts."""
    signal = event['workflow_run']
    repo = os.environ['GITHUB_REPOSITORY']
    if not (event['action'] == 'completed' and signal['conclusion'] == 'success'
            and signal['event'] == 'pull_request'
            and signal['path'] == '.github/workflows/release-request.yml'
            and (signal['head_repository'] or {}).get('full_name') == repo
            and signal['actor']['login'] == os.environ['GITHUB_ACTOR']
            and signal['run_attempt'] == 1
            and re.fullmatch('[0-9a-f]{40}', signal['head_sha'])):
        return None
    branch = signal['head_branch']
    if not branch or branch.startswith('release/auto-'):
        return None
    return matching_pr(default, branch, signal['head_sha'], signal.get('pull_requests'))


def matching_pr(default, branch, sha, linked):
    # GitHub may leave workflow_run.pull_requests empty. Require a unique live match.
    repo = os.environ['GITHUB_REPOSITORY']
    query = urlencode({'head': repo.split('/')[0] + ':' + branch,
                       'base': default, 'state': 'open', 'per_page': 2})
    matches = api('pulls?' + query)
    if len(matches) != 1 or not eligible(matches[0], default, sha, branch):
        return None
    if linked and [p['number'] for p in linked] != [matches[0]['number']]:
        return None
    return matches[0]


def protected_request(event, default):
    """Only the writer's explicit release label authorizes this PR head."""
    repo = os.environ['GITHUB_REPOSITORY']
    ref = f'refs/heads/{default}'
    policy(os.environ['PRODUCT'])
    require(os.environ['VERSION_SCHEME'] == 'compact'
            and os.environ['GITHUB_REF'] == ref
            and os.environ['GITHUB_WORKFLOW_REF'] == f'{repo}/.github/workflows/beta.yml@{ref}'
            and event['repository']['full_name'] == repo
            and event['sender']['login'] == os.environ['GITHUB_ACTOR'],
            'Unexpected protected release context')
    if os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch':
        require(not event.get('pull_request') and 'workflow_run' not in event, 'Invalid dispatch')
        return None
    require(os.environ['GITHUB_EVENT_NAME'] == 'pull_request_target'
            and event['action'] == 'labeled' and event['label']['name'] == 'release',
            'Expected an explicit release label')
    pr = event['pull_request']
    branch, sha = pr['head']['ref'], pr['head']['sha']
    if not (pr['number'] == event['number'] and branch and branch not in (default, 'release-state')
            and re.fullmatch('[0-9a-f]{40}', sha)
            and eligible(pr, default, sha, branch)):
        return None
    return matching_pr(default, branch, sha, [pr])


def check_build_inputs(base, source):
    """Compare complete Git trees, including modes, before running a privileged build."""
    allowed = re.compile(policy(os.environ['PRODUCT'])['allowed_source'])

    def inputs(commit):
        tree = api(f'git/trees/{commit}?recursive=1')
        require(tree['truncated'] is False and tree['tree'], 'Incomplete release tree')
        result = {}
        for entry in tree['tree']:
            path = entry['path']
            if entry['type'] == 'tree':
                continue
            if (entry['type'] == 'blob' and entry['mode'] == '100644'
                    and allowed.fullmatch(path)):
                continue
            result[path] = entry['mode'], entry['type'], entry['sha']
        return result

    require(inputs(base) == inputs(source),
            'Release build inputs changed; review and merge first, then dispatch from the default branch')


def check_writer(actor):
    permission = api(f'collaborators/{actor}/permission')['permission']
    require(permission in ('admin', 'write', 'maintain'), 'Only repository writers can request a release')


def current(meta, existing=None):
    active = state() if existing is None else existing
    require(active is not None and active['run_id'] == meta['run_id'] and active['candidate'] == meta['candidate'], 'Superseded candidate; no publication permitted')
    if active.get('request_actor') or meta.get('request_actor'):
        require(all(active[k] == meta[k] for k in ('request_actor', 'request_branch', 'source_pr',
                                                   'source', 'base', 'default', 'tree', 'pr', 'branch')),
                'Protected release identity changed')
    if meta.get('version_scheme') == 'compact':
        reservation = json.loads(get_file(RESERVATION, 'release-state'))
        require(all(reservation[k] == meta[k] for k in ('run_id', 'source', 'base', 'version', 'candidate')),
                'Superseded reservation')
    if meta.get('source_pr'):
        pr = api(f'pulls/{meta["source_pr"]}')
        require((pr['state'] == 'open' or active.get('phase') == 'released') and pr['head']['sha'] == meta['source'], 'Source PR changed or closed; candidate superseded')
        if meta.get('request_branch') and active.get('phase') != 'released':
            require(eligible(pr, meta['default'], meta['source'], meta['request_branch']),
                    'Release request withdrawn')
            if meta.get('request_actor'):
                check_writer(meta['request_actor'])
                candidate = api(f'pulls/{meta["pr"]}')
                repo = os.environ['GITHUB_REPOSITORY']
                require(candidate['head']['sha'] == meta['candidate']
                        and candidate['head']['ref'] == meta['branch']
                        and candidate['head']['repo']['full_name'] == repo
                        and candidate['base']['ref'] == meta['default']
                        and candidate['base']['repo']['full_name'] == repo
                        and (candidate['merged'] or (
                            candidate['state'] == 'open' and not candidate['draft']
                            and candidate['base']['sha'] == meta['base'])),
                        'Candidate PR changed')
    return active


def write_state(meta, path='.release-state.json'):
    ref = api('git/ref/heads/release-state', missing=True)
    parent = ref['object']['sha'] if ref else meta['base']
    tree = api(f'git/commits/{parent}')['tree']['sha']
    blob = api('git/blobs', 'POST', {'content': json.dumps(meta, sort_keys=True), 'encoding': 'utf-8'})['sha']
    tree = api('git/trees', 'POST', {'base_tree': tree, 'tree': [{'path': path, 'mode': '100644', 'type': 'blob', 'sha': blob}]})['sha']
    commit = api('git/commits', 'POST', {'message': f'Release intent {meta["run_id"]}', 'tree': tree, 'parents': [parent]})['sha']
    if ref:
        api('git/refs/heads/release-state', 'PATCH', {'sha': commit, 'force': False})
    else:
        api('git/refs', 'POST', {'ref': 'refs/heads/release-state', 'sha': commit})


def allocate_version(today, versions):
    pattern = re.compile(re.escape(today) + r'\.([1-9][0-9]*)$')
    used = [int(m[1]) for v in versions if (m := pattern.fullmatch(v))]
    return f'{today}.{max(used, default=0) + 1}'


COMPACT = re.compile(r'([0-9]{6})\.([1-9][0-9]*)')
RESERVATION = '.compact-reservation.json'


def compact_serial(version):
    match = COMPACT.fullmatch(version)
    require(match, 'Expected yyMMdd.x with positive unpadded x')
    datetime.strptime('20' + match[1], '%Y%m%d')
    return int(match[2])


def reserve_compact(previous, run_id, source, base, now):
    # Separate file survives legacy state updates and failed PR creation.
    raw = get_file(RESERVATION, 'release-state')
    last = json.loads(raw) if raw else None
    high = 0
    if last:
        high = compact_serial(last['version'])
        require(run_id >= last['run_id'], 'Newer reservation exists')
        if last['run_id'] == run_id:
            require((source, base) == (last['source'], last['base']), 'Reservation changed')
            return last
    if previous and COMPACT.fullmatch(previous['version']):
        high = max(high, compact_serial(previous['version']))
    # Include bare tags and Beta tags across all pages, regardless of date.
    page = 1
    while True:
        tags = api(f'tags?per_page=100&page={page}')
        for tag in tags:
            match = re.fullmatch(r'v([0-9]{6}\.[1-9][0-9]*)(?:-beta\.[0-9]+)?', tag['name'])
            if match:
                high = max(high, compact_serial(match[1]))
        if len(tags) < 100:
            break
        page += 1
    version = f'{now:%y%m%d}.{high + 1}'
    reservation = dict(version=version, run_id=run_id, source=source, base=base)
    write_state(reservation, RESERVATION)
    return reservation


def compact_parent(reservation, branch):
    """Anchor the branch to this run before creating it. Never adopt arbitrary refs."""
    base, source = reservation['base'], reservation['source']
    ref = api(f'git/ref/heads/{branch}', missing=True)
    if 'anchor' not in reservation:
        require(not ref, 'Candidate branch already exists')
        tree = api(f'git/commits/{base}')['tree']['sha']
        reservation['anchor'] = api('git/commits', 'POST', {
            'message': f'Prepare candidate {reservation["run_id"]} from {source}',
            'tree': tree, 'parents': [base]})['sha']
        write_state(reservation, RESERVATION)
    anchor = reservation['anchor']
    if not ref:
        require('parent' not in reservation, 'Candidate branch removed')
        api('git/refs', 'POST', {'ref': f'refs/heads/{branch}', 'sha': anchor})
    head = ref['object']['sha'] if ref else anchor
    if 'parent' in reservation:
        require(head in (reservation['parent'], reservation.get('candidate')), 'Candidate branch changed')
        return reservation['parent']
    message = f'Prepare source {source} for release'
    if head == anchor and base != source:
        merged = api('merges', 'POST', {'base': branch, 'head': source, 'commit_message': message})
        head = merged['sha'] if merged else anchor
    elif head != anchor:
        merge = api(f'git/commits/{head}')
        require([p['sha'] for p in merge['parents']] == [anchor, source]
                and merge['message'] == message and merge['verification']['verified'],
                'Unexpected candidate merge')
    reservation['parent'] = head
    write_state(reservation, RESERVATION)
    return head


def compact_commit(reservation, branch, path, raw, message):
    parent = reservation['parent']
    if 'candidate' not in reservation:
        tree = api(f'git/commits/{parent}')['tree']['sha']
        tree = api('git/trees', 'POST', {'base_tree': tree, 'tree': [
            {'path': path, 'mode': '100644', 'type': 'blob', 'content': raw.decode()}]})['sha']
        reservation['candidate'] = api('git/commits', 'POST', {
            'message': message, 'tree': tree, 'parents': [parent]})['sha']
        write_state(reservation, RESERVATION)
    candidate = reservation['candidate']
    head = api(f'git/ref/heads/{branch}')['object']['sha']
    if head != candidate:
        require(head == parent, 'Candidate branch changed')
        api(f'git/refs/heads/{branch}', 'PATCH', {'sha': candidate, 'force': False})
    return candidate


def candidate_pr(request, candidate, compact):
    if compact:
        repo = os.environ['GITHUB_REPOSITORY']
        query = urlencode(dict(head=repo.split('/')[0] + ':' + request['head'], state='all', per_page=2))
        found = api('pulls?' + query)
        if found:
            pr = found[0]
            require(len(found) == 1 and pr['state'] == 'open' and not pr['draft']
                    and pr['head']['sha'] == candidate and pr['head']['ref'] == request['head']
                    and pr['head']['repo']['full_name'] == repo and pr['base']['ref'] == request['base']
                    and pr['body'] == request['body'], 'Unexpected candidate PR')
            return pr
    return api('pulls', 'POST', request)


def validate_identity(meta):
    if meta.get('version_scheme') == 'compact':
        compact_serial(meta['version'])
        stable = 'v' + meta['version']
        require(meta['stable_tag'] == stable and meta['beta_tag'] == f'{stable}-beta.{meta["run_id"]}',
                'Inconsistent compact tags')


def prepare():
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    repo = api('')
    default = repo['default_branch']
    source_pr = event.get('pull_request')
    actor = os.environ['GITHUB_ACTOR']
    check_writer(actor)
    protected = os.getenv('PROTECTED_RELEASE_REQUEST') == '1'
    if os.getenv('GITHUB_EVENT_NAME') == 'pull_request_target' or os.getenv('VERSION_SCHEME') == 'compact':
        require(protected, 'Protected release request must be enabled')
    if protected:
        source_pr = protected_request(event, default)
        if os.environ['GITHUB_EVENT_NAME'] != 'workflow_dispatch' and not source_pr:
            print('Ignoring ineligible release label')
            return None
    elif 'workflow_run' in event:
        source_pr = release_request(event, default)
        if not source_pr:
            print('Ignoring ineligible release request')
            return None
    if source_pr:
        require(source_pr['head']['repo']['full_name'] == os.environ['GITHUB_REPOSITORY'] and not source_pr['draft'], 'Only ready same-repository PRs can release')
        require(not source_pr['head']['ref'].startswith('release/auto-'), 'Candidate PR cannot recursively release')
        source = source_pr['head']['sha']
    else:
        source = event['inputs']['source_ref']
        require(re.fullmatch('[0-9a-f]{40}', source), 'source_ref must be an exact commit')
    base = api(f'git/ref/heads/{default}')['object']['sha']
    run_id = int(os.environ['GITHUB_RUN_ID'])
    previous = state()
    if previous:
        require(run_id >= previous['run_id'], 'A newer release request already exists')
        if run_id == previous['run_id']:
            require(previous['source'] == source, 'Rerun source changed')
            current(previous)
            return previous
        if ('workflow_run' in event or (protected and source_pr)) and previous['source'] == source:
            print('Source already registered; retry the original run if needed')
            return None
    if not source_pr:
        require(api(f'commits/{source}/branches-where-head'), 'Manual source must be a repository branch head')
    if protected:
        require(os.environ['GITHUB_WORKFLOW_SHA'] == os.environ['GITHUB_SHA'] == base,
                'Release workflow is no longer at the default branch head')
        if source_pr:
            require(event['pull_request']['base']['sha'] == base, 'Release request base changed')
    product = os.environ['PRODUCT']
    version_file = policy(product)['version_file']
    scheme = os.getenv('VERSION_SCHEME', 'calendar')
    require(scheme in ('calendar', 'compact'), 'Unknown VERSION_SCHEME')
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    branch = f'release/auto-{run_id}'
    if scheme == 'compact':
        if protected and source != base:
            check_build_inputs(base, source)
        reservation = reserve_compact(previous, run_id, source, base, now)
        version = reservation['version']
        parent = compact_parent(reservation, branch)
        if protected and source != base:
            check_build_inputs(base, parent)
    else:
        releases = api('releases?per_page=100')
        versions = [r['tag_name'].removeprefix('v').split('-beta.')[0] for r in releases]
        if previous:
            versions.append(previous['version'])
        raw = get_file(version_file, default)
        versions.append(raw.decode().strip() if not sparkle(product) else plistlib.loads(raw)['CFBundleShortVersionString'])
        version = allocate_version(now.strftime('%Y.%m.%d'), versions)
        api('git/refs', 'POST', {'ref': f'refs/heads/{branch}', 'sha': base})
        api('merges', 'POST', {'base': branch, 'head': source, 'commit_message': f'Prepare source {source} for release'})
        parent = api(f'git/ref/heads/{branch}')['object']['sha']
    old = api(f'contents/{version_file}?ref={parent}')
    raw = base64.b64decode(old['content'])
    if not sparkle(product):
        raw = (version + '\n').encode()
    else:
        plist = plistlib.loads(raw)
        plist['CFBundleShortVersionString'] = version + ('.0' if scheme == 'compact' else '')
        raw = plistlib.dumps(plist, sort_keys=False)
    message = f'Release {product} {version}'
    if os.getenv('CANDIDATE_SKIP_PR_CI') == '1':
        message += '\n\n[skip ci]'
    if scheme == 'compact':
        candidate = compact_commit(reservation, branch, version_file, raw, message)
    else:
        result = api(f'contents/{version_file}', 'PUT', {'message': message, 'branch': branch, 'sha': old['sha'], 'content': base64.b64encode(raw).decode()})
        candidate = result['commit']['sha']
    tree = api(f'git/commits/{candidate}')['tree']['sha']
    pr = candidate_pr({'title': f'Release {product} {version}', 'head': branch, 'base': default,
        'body': f'Automatic candidate from source `{source}`. Candidate `{candidate}`.\nBeta builds immediately; checks run in parallel. The same artifact promotes automatically.\nRun: https://github.com/{os.environ["GITHUB_REPOSITORY"]}/actions/runs/{run_id}'},
        candidate, scheme == 'compact')
    meta = {'product': product, 'version': version, 'source': source, 'source_pr': source_pr['number'] if source_pr else None, 'candidate': candidate, 'tree': tree, 'base': base, 'default': default, 'branch': branch, 'pr': pr['number'], 'run_id': run_id, 'beta_tag': f'v{version}-beta.{run_id}', 'stable_tag': f'v{version}', 'phase': 'preparing'}
    if protected and source_pr:
        meta['request_actor'] = actor
        meta['request_branch'] = source_pr['head']['ref']
    elif 'workflow_run' in event:
        meta['request_branch'] = source_pr['head']['ref']
    if scheme == 'compact':
        meta['version_scheme'] = scheme
    write_state(meta)
    if previous and previous.get('phase') != 'released':
        old_pr = api(f'pulls/{previous["pr"]}')
        if old_pr['state'] == 'open' and old_pr['head']['sha'] == previous['candidate'] and old_pr['head']['ref'].startswith('release/auto-'):
            api(f'pulls/{previous["pr"]}', 'PATCH', {'state': 'closed'})
    print(f'Candidate PR: {pr["html_url"]}')
    return meta


def manifest(meta, directory):
    validate_identity(meta)
    name = asset_name(meta)
    path = directory / name
    require(path.is_file(), f'Missing artifact {name}')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (directory / (name + '.sha256')).write_text(f'{digest}  {name}\n')
    result = dict(meta, asset=name, sha256=digest)
    result.pop('request_actor', None)
    (directory / 'release-manifest.json').write_text(json.dumps(result, sort_keys=True) + '\n')
    return result


def verify_payload(meta, directory):
    validate_identity(meta)
    manifest_path = directory / 'release-manifest.json'
    payload = json.loads(manifest_path.read_text())
    for field in ('product', 'version', 'candidate', 'tree', 'run_id', 'beta_tag'):
        require(payload[field] == meta[field], f'Manifest mismatch: {field}')
    if meta.get('version_scheme') == 'compact':
        for field in ('version_scheme', 'stable_tag', 'source'):
            require(payload.get(field) == meta[field], f'Manifest mismatch: {field}')
    name = asset_name(meta)
    require(payload['asset'] == name, 'Unexpected artifact path')
    digest = hashlib.sha256((directory / name).read_bytes()).hexdigest()
    require(digest == payload['sha256'], 'Artifact SHA mismatch')
    require((directory / (name + '.sha256')).read_text().split() == [digest, name], 'Checksum mismatch')
    if not sparkle(meta['product']):
        product = meta["product"]
        prefix = f'{product}-{meta["version"]}/'
        with tarfile.open(directory / name) as archive:
            members = archive.getmembers()
            require(members, 'Empty archive')
            for member in members:
                require(member.name.startswith(prefix) and '..' not in Path(member.name).parts and not member.issym() and not member.islnk(), 'Unsafe archive')
            require(archive.extractfile(prefix + policy(product)['version_file']).read().decode().strip() == meta['version'], 'Embedded version mismatch')
            if meta.get('version_scheme') == 'compact':
                require(len({str(Path(m.name)) for m in members}) == len(members)
                        and all(m.isfile() or m.isdir() for m in members), 'Unsafe archive members')
                binaries = policy(product)['binaries']
                require(isinstance(binaries, list) and binaries and
                        all(re.fullmatch('[A-Za-z0-9_-]+', name) for name in binaries), 'Invalid binary list')
                entries = [m for m in members if Path(m.name).parts[1:2] == ('bin',)]
                require(sorted(m.name for m in entries if not (m.name == prefix + 'bin' and m.isdir()))
                        == sorted(prefix + 'bin/' + binary for binary in binaries), 'Unexpected bin entries')
                for binary in binaries:
                    entry = archive.getmember(prefix + 'bin/' + binary)
                    require(entry.isfile() and entry.size and entry.mode & 0o100, 'Invalid executable')
    return payload


def publish_beta(meta, directory):
    current(meta)
    payload = verify_payload(meta, directory)
    existing = api(f'releases/tags/{meta["beta_tag"]}', missing=True)
    if existing:
        require(existing['prerelease'] and not existing['draft'], 'Existing candidate is not a published prerelease')
        assets = {a['name']: a for a in existing['assets']}
        require(assets.get(payload['asset'], {}).get('digest') == 'sha256:' + payload['sha256'], 'Refusing to replace candidate bytes')
    else:
        files = [str(directory / payload['asset']), str(directory / (payload['asset'] + '.sha256')), str(directory / 'release-manifest.json')]
        if sparkle(meta['product']):
            files += [str(directory / 'appcast-beta.xml'), str(directory / 'appcast.xml')]
        current(meta)
        run('gh', 'release', 'create', meta['beta_tag'], *files, '--repo', os.environ['GITHUB_REPOSITORY'], '--target', meta['candidate'], '--prerelease', '--latest=false', '--title', f'{meta["product"]} {meta["version"]} Beta', '--notes', f'Candidate commit: {meta["candidate"]}\nSHA-256: {payload["sha256"]}\nCI runs in parallel; promotion is automatic after checks pass.')
    if sparkle(meta['product']):
        current(meta)
        feed = api('releases/tags/beta', missing=True)
        if feed is None:
            run('gh', 'release', 'create', 'beta', str(directory / 'appcast-beta.xml'), '--repo', os.environ['GITHUB_REPOSITORY'], '--target', meta['candidate'], '--prerelease', '--latest=false', '--title', f'{meta["product"]} Beta Update Feed')
        else:
            run('gh', 'release', 'upload', 'beta', str(directory / 'appcast-beta.xml'), '--repo', os.environ['GITHUB_REPOSITORY'], '--clobber')
    print(f'BETA_READY {meta["beta_tag"]} {payload["sha256"]}')


def published_assets(meta, merged_sha, digest):
    """Verify both published tags and the GitHub digests of every promoted file."""
    name = asset_name(meta)
    files = [name, name + '.sha256', 'release-manifest.json']
    if sparkle(meta['product']):
        files.append('appcast.xml')
    expected = None
    for beta, tag, sha in ((True, meta['beta_tag'], meta['candidate']),
                           (False, meta['stable_tag'], merged_sha)):
        ref = api(f'git/ref/tags/{tag}')['object']
        require(ref['type'] == 'commit' and ref['sha'] == sha, 'Unexpected published tag')
        release = api(f'releases/tags/{tag}')
        require(release['tag_name'] == tag and not release['draft'] and release['prerelease'] is beta,
                'Unexpected release type')
        assets = {a['name']: a.get('digest') for a in release['assets']
                  if a['state'] == 'uploaded' and a['name'] in files}
        require(assets.keys() == set(files) and assets[name] == 'sha256:' + digest
                and all(re.fullmatch(r'sha256:[0-9a-f]{64}', d or '') for d in assets.values()),
                'Missing or mismatched published file')
        require(expected is None or assets == expected, 'Promoted files differ from Beta')
        expected = assets


def promote(meta, directory):
    current(meta)
    # Re-read exact candidate bytes from GitHub, never from a rebuild.
    directory.mkdir(parents=True, exist_ok=True)
    run('gh', 'release', 'download', meta['beta_tag'], '--repo', os.environ['GITHUB_REPOSITORY'], '--dir', str(directory))
    payload = verify_payload(meta, directory)
    release = api(f'releases/tags/{meta["beta_tag"]}')
    require(release['prerelease'] and not release['draft'], 'Not a published beta')
    pr = api(f'pulls/{meta["pr"]}')
    require(pr['head']['sha'] == meta['candidate'], 'Candidate PR changed')
    if not pr['merged']:
        require(pr['state'] == 'open', 'Candidate PR closed')
        current(meta)
        merged = api(f'pulls/{meta["pr"]}/merge', 'PUT', {'sha': meta['candidate'], 'merge_method': 'squash', 'commit_title': f'Release {meta["product"]} {meta["version"]}'})
        require(merged['merged'], 'Branch protection rejected merge')
        merged_sha = merged['sha']
    else:
        merged_sha = pr['merge_commit_sha']
    require(api(f'git/commits/{merged_sha}')['tree']['sha'] == meta['tree'], 'Merged tree differs from tested candidate')
    current(meta)
    tag = meta['stable_tag']
    stable = api(f'releases/tags/{tag}', missing=True)
    if stable:
        # A previous attempt may have published successfully before recording state.
        published_assets(meta, merged_sha, payload['sha256'])
        print('Stable release already published with the same bytes')
    else:
        tag_ref = api(f'git/ref/tags/{tag}', missing=True)
        if tag_ref is None:
            current(meta)
            api('git/refs', 'POST', {'ref': f'refs/tags/{tag}', 'sha': merged_sha})
        else:
            require(tag_ref['object']['type'] == 'commit' and tag_ref['object']['sha'] == merged_sha, 'Stable tag points to wrong commit')
        current(meta)
        files = [str(directory / payload['asset']), str(directory / (payload['asset'] + '.sha256')), str(directory / 'release-manifest.json')]
        if sparkle(meta['product']):
            files.append(str(directory / 'appcast.xml'))
        run('gh', 'release', 'create', tag, *files, '--repo', os.environ['GITHUB_REPOSITORY'], '--verify-tag', '--latest', '--title', f'{meta["product"]} {meta["version"]}', '--notes', f'Automatically promoted from {meta["beta_tag"]}.\nCandidate: {meta["candidate"]}\nMerged commit: {merged_sha}\nSHA-256: {payload["sha256"]}\nSame artifact; no rebuild, re-signing or re-notarization.')
    active = current(meta)
    if active['phase'] == 'released':
        require(active['merged'] == merged_sha and active['sha256'] == payload['sha256'],
                'Conflicting release state')
    else:
        write_state(dict(meta, phase='released', merged=merged_sha, sha256=payload['sha256']))
    if meta.get('source_pr'):
        source = api(f'pulls/{meta["source_pr"]}')
        require(source['head']['sha'] == meta['source'], 'Source PR changed after promotion')
        if source['state'] == 'open':
            api(f'pulls/{meta["source_pr"]}', 'PATCH', {'state': 'closed'})
    print(f'RELEASED {tag} {payload["sha256"]}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['prepare', 'manifest', 'beta', 'promote', 'check'])
    args = parser.parse_args()
    if args.mode == 'prepare':
        meta = prepare()
        if meta and os.getenv('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                for key in ('candidate', 'version', 'pr'):
                    output.write(f'{key}={meta[key]}\n')
                output.write('metadata=' + json.dumps(meta, separators=(',', ':')) + '\n')
    else:
        meta = json.loads(os.environ['RELEASE_JSON'])
        directory = Path(os.environ.get('RELEASE_DIRECTORY', 'dist')).resolve()
        if args.mode == 'manifest':
            manifest(meta, directory)
        elif args.mode == 'beta':
            publish_beta(meta, directory)
        elif args.mode == 'promote':
            promote(meta, directory)
        else:
            current(meta)


if __name__ == '__main__':
    main()
