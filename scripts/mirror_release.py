#!/usr/bin/env python3
"""Mirror a weekly MINOR GitHub release to a downstream repository.

Usage:
    python3 -I scripts/mirror_release.py \\
        --tag v1.3.0 \\
        --source-repo owner/source \\
        [--target-repo owner/target] \\
        [--dry-run]

The token for the target repository is read from TARGET_REPO_TOKEN (never
from a command-line argument or logged).  The source token is the standard
GITHUB_TOKEN read from GH_TOKEN or GITHUB_TOKEN.

Only tags matching ^v[0-9]+\\.[1-9][0-9]*\\.0$ are mirrored; PATCH and
MAJOR tags are skipped with a successful exit.

Idempotent: if the target already has a release for the tag, the script
exits successfully without writing anything.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Optional, Tuple

MINOR_TAG_RE = re.compile(r'^v[0-9]+\.[1-9][0-9]*\.0$')

_API_BASE = 'https://api.github.com'


class GitHubClient:
    def __init__(self, token: str) -> None:
        self._token = token

    def _request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        url = f'{_API_BASE}{path}'
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                'Authorization': f'Bearer {self._token}',
                'Accept': 'application/vnd.github+json',
                'X-GitHub-Api-Version': '2022-11-28',
                'Content-Type': 'application/json',
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())

    def get(self, path: str) -> dict:
        return self._request('GET', path)

    def post(self, path: str, body: dict) -> dict:
        return self._request('POST', path, body)


def _get_source_release(client: GitHubClient, repo: str, tag: str) -> Tuple[str, str]:
    """Return (title, body) for the named release on the source repo."""
    data = client.get(f'/repos/{repo}/releases/tags/{tag}')
    return data.get('name') or tag, data.get('body') or ''


def _target_release_exists(client: GitHubClient, repo: str, tag: str) -> bool:
    """Return True when the target repo already has a release for tag."""
    try:
        client.get(f'/repos/{repo}/releases/tags/{tag}')
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def _get_target_head_sha(client: GitHubClient, repo: str) -> str:
    """Return the HEAD commit SHA of the target repo's default branch."""
    repo_data = client.get(f'/repos/{repo}')
    default_branch = repo_data.get('default_branch', 'main')
    ref_data = client.get(f'/repos/{repo}/git/ref/heads/{default_branch}')
    return ref_data['object']['sha']


def _ensure_annotated_tag(client: GitHubClient, repo: str, tag: str, sha: str) -> None:
    """Create an annotated tag object and ref on the target repo.

    Guards with a GET first: if the tag ref already exists (a prior partial run
    created it before failing), returns early without creating a new tag object,
    which would become an orphaned git object in the target repository.
    """
    try:
        client.get(f'/repos/{repo}/git/ref/tags/{tag}')
        return  # ref already exists -- nothing to create
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    tag_obj = client.post(f'/repos/{repo}/git/tags', {
        'tag': tag,
        'message': f'Release {tag}',
        'object': sha,
        'type': 'commit',
    })
    client.post(f'/repos/{repo}/git/refs', {
        'ref': f'refs/tags/{tag}',
        'sha': tag_obj['sha'],
    })


def _create_release(
    client: GitHubClient,
    repo: str,
    tag: str,
    title: str,
    body: str,
) -> None:
    """Create a GitHub Release on the target repo."""
    client.post(f'/repos/{repo}/releases', {
        'tag_name': tag,
        'name': title,
        'body': body,
    })


def run(
    tag: str,
    source_repo: str,
    target_repo: str,
    source_token: str,
    target_token: str,
    dry_run: bool = False,
) -> int:
    """Mirror one release.  Returns 0 on success, 1 on error."""
    if not MINOR_TAG_RE.match(tag):
        print(f'mirror_release: skipping non-MINOR tag {tag!r}', flush=True)
        return 0

    source_client = GitHubClient(source_token)
    target_client = GitHubClient(target_token)

    title, body = _get_source_release(source_client, source_repo, tag)
    print(f'mirror_release: source release {tag!r}: title={title!r}', flush=True)

    if _target_release_exists(target_client, target_repo, tag):
        print(
            f'mirror_release: target already has release {tag!r}, skipping',
            flush=True,
        )
        return 0

    if dry_run:
        print(
            f'mirror_release: dry-run: would create tag {tag!r} and '
            f'release {title!r} on {target_repo}',
            flush=True,
        )
        return 0

    sha = _get_target_head_sha(target_client, target_repo)
    _ensure_annotated_tag(target_client, target_repo, tag, sha)
    _create_release(target_client, target_repo, tag, title, body)
    print(f'mirror_release: mirrored {tag!r} to {target_repo}', flush=True)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Mirror a MINOR release to a downstream repository.',
    )
    parser.add_argument('--tag', required=True, help='Release tag (e.g. v1.3.0)')
    parser.add_argument('--source-repo', required=True, help='Source repo (owner/name)')
    parser.add_argument(
        '--target-repo',
        default=os.environ.get('MIRROR_TARGET_REPO', 'agbush/ai-coding-standards'),
        help='Target repo (owner/name)',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Log intended actions without writing',
    )
    args = parser.parse_args()

    target_token = os.environ.get('TARGET_REPO_TOKEN', '')
    if not target_token:
        print(
            'mirror_release: error: TARGET_REPO_TOKEN is not set or empty',
            file=sys.stderr,
        )
        sys.exit(1)

    source_token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN', '')
    if not source_token:
        print(
            'mirror_release: error: GH_TOKEN and GITHUB_TOKEN are both unset or empty',
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        sys.exit(run(
            args.tag, args.source_repo, args.target_repo,
            source_token, target_token, args.dry_run,
        ))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode('utf-8', errors='replace')
        except Exception:
            detail = '(unreadable)'
        print(
            f'mirror_release: error: HTTP {exc.code} from GitHub API: {detail}',
            file=sys.stderr,
        )
        sys.exit(1)
    except Exception as exc:
        print(f'mirror_release: error: {exc}', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
