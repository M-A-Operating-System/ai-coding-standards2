"""Tests for scripts/mirror_release.py -- issue #909.

Covers:
- Scenario: MINOR tag is mirrored (creates annotated tag and release on target).
- Scenario: Mirroring an already-mirrored release is a no-op (idempotent skip).
- Scenario: Non-MINOR tags (PATCH, MAJOR) are skipped without writing.
- Scenario: dry_run mode logs intended actions without writing.
- Scenario: Missing or invalid token fails with a clear error.
"""
import os
import sys
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import mirror_release


_SOURCE_REPO = 'org/source'
_TARGET_REPO = 'org/target'
_SOURCE_TOKEN = 'fake-source-token'
_TARGET_TOKEN = 'fake-target-token'
_HEAD_SHA = 'abc123def456abc123def456abc123def456abc1'
_TAG_OBJ_SHA = 'tagsha789tagsha789tagsha789tagsha789tags'
_RELEASE = {'name': 'v1.3.0 Release', 'body': 'Release notes here.'}


def _make_client(tag, source_release, target_has_release=False, tag_ref_exists=False):
    """Return a mock GitHubClient with canned responses.

    get() dispatches on path:
      /repos/org/source/releases/tags/<tag>  -> source_release
      /repos/org/target/releases/tags/<tag>  -> source_release or 404
      /repos/org/target/git/ref/tags/<tag>   -> ref data or 404 (tag_ref_exists)
      /repos/org/target                      -> {'default_branch': 'main'}
      /repos/org/target/git/ref/heads/main   -> {'object': {'sha': _HEAD_SHA}}
    post() returns a tag object sha for /git/tags and {} for everything else.

    run() now creates two GitHubClient instances (source and target); when
    GitHubClient is patched with return_value=mock_client both instances
    resolve to the same object, so a single mock covers all paths.
    """
    client = MagicMock()

    def get_side_effect(path):
        if path == f'/repos/{_SOURCE_REPO}/releases/tags/{tag}':
            return source_release
        if path == f'/repos/{_TARGET_REPO}/releases/tags/{tag}':
            if target_has_release:
                return source_release
            raise urllib.error.HTTPError(path, 404, 'Not Found', {}, None)
        if path == f'/repos/{_TARGET_REPO}/git/ref/tags/{tag}':
            if tag_ref_exists:
                return {'ref': f'refs/tags/{tag}', 'object': {'sha': _TAG_OBJ_SHA}}
            raise urllib.error.HTTPError(path, 404, 'Not Found', {}, None)
        if path == f'/repos/{_TARGET_REPO}':
            return {'default_branch': 'main'}
        if path == f'/repos/{_TARGET_REPO}/git/ref/heads/main':
            return {'object': {'sha': _HEAD_SHA}}
        raise AssertionError(f'unexpected get path: {path!r}')

    def post_side_effect(path, body):
        if '/git/tags' in path:
            return {'sha': _TAG_OBJ_SHA}
        return {}

    client.get.side_effect = get_side_effect
    client.post.side_effect = post_side_effect
    return client


class TestMinorTagMirrored:
    """Scenario: Weekly MINOR release is mirrored to target repository."""

    def test_minor_tag_returns_success(self):
        mock_client = _make_client('v1.3.0', _RELEASE)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            result = mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert result == 0

    def test_minor_tag_creates_annotated_tag(self):
        mock_client = _make_client('v1.3.0', _RELEASE)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        post_paths = [c.args[0] for c in mock_client.post.call_args_list]
        assert any('/git/tags' in p for p in post_paths), (
            f'expected a /git/tags post; calls were: {post_paths}'
        )
        assert any('/git/refs' in p for p in post_paths), (
            f'expected a /git/refs post; calls were: {post_paths}'
        )

    def test_minor_tag_creates_release(self):
        mock_client = _make_client('v1.3.0', _RELEASE)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        post_paths = [c.args[0] for c in mock_client.post.call_args_list]
        assert any('/releases' in p and '/git' not in p for p in post_paths), (
            f'expected a /releases post; calls were: {post_paths}'
        )

    def test_release_post_carries_source_title_and_body(self):
        source = {'name': 'Weekly v1.4.0', 'body': 'Important fixes.'}
        mock_client = _make_client('v1.4.0', source)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            mirror_release.run(
                'v1.4.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        release_call = next(
            (c for c in mock_client.post.call_args_list
             if '/releases' in c.args[0] and '/git' not in c.args[0]),
            None,
        )
        assert release_call is not None
        body = release_call.args[1]
        assert body['name'] == 'Weekly v1.4.0'
        assert body['body'] == 'Important fixes.'
        assert body['tag_name'] == 'v1.4.0'

    def test_v0_minor_tag_is_also_mirrored(self):
        """v0.X.0 weekly tags (current cadence) must be mirrored."""
        mock_client = _make_client('v0.5.0', _RELEASE)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            result = mirror_release.run(
                'v0.5.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert result == 0
        post_paths = [c.args[0] for c in mock_client.post.call_args_list]
        assert any('/releases' in p and '/git' not in p for p in post_paths)


class TestIdempotentSkip:
    """Scenario: Mirroring an already-mirrored release is a no-op."""

    def test_existing_release_returns_success(self):
        mock_client = _make_client('v1.3.0', _RELEASE, target_has_release=True)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            result = mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert result == 0

    def test_existing_release_makes_no_post_calls(self):
        mock_client = _make_client('v1.3.0', _RELEASE, target_has_release=True)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert mock_client.post.call_count == 0, (
            f'expected no post calls on idempotent skip; '
            f'got {mock_client.post.call_count}'
        )

    def test_tag_ref_already_exists_on_second_run(self):
        """Tag ref existing from prior partial run must succeed without orphaned objects."""
        mock_client = _make_client('v1.3.0', _RELEASE, tag_ref_exists=True)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            result = mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert result == 0
        post_paths = [c.args[0] for c in mock_client.post.call_args_list]
        assert not any('/git/tags' in p for p in post_paths), (
            'must not create a new tag object when ref already exists (would be orphaned)'
        )


class TestTagGuardSkip:
    """Scenario: Non-matching tags are skipped without writing to the target."""

    @pytest.mark.parametrize('tag', [
        'v1.3.1',   # PATCH
        'v2.0.0',   # MAJOR (minor=0, does not match)
        'v1.0.0',   # 1.0 initial release (minor=0)
        'v1.0.1',   # PATCH on major
        'v0.0.1',   # PATCH pre-release
        'not-a-tag',
        'v1',
        'v1.2',
    ])
    def test_non_minor_tag_skips(self, tag):
        mock_client = MagicMock()
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            result = mirror_release.run(
                tag, _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert result == 0, f'expected 0 for tag {tag!r}'
        assert mock_client.get.call_count == 0, (
            f'expected no API calls for non-MINOR tag {tag!r}'
        )
        assert mock_client.post.call_count == 0, (
            f'expected no API calls for non-MINOR tag {tag!r}'
        )


class TestDryRun:
    """Scenario: dry_run mode logs intended actions without writing."""

    def test_dry_run_returns_success(self):
        mock_client = _make_client('v1.3.0', _RELEASE)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            result = mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
                dry_run=True,
            )
        assert result == 0

    def test_dry_run_makes_no_post_calls(self):
        mock_client = _make_client('v1.3.0', _RELEASE)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
                dry_run=True,
            )
        assert mock_client.post.call_count == 0, (
            f'dry_run must not make any post calls; '
            f'got {mock_client.post.call_count}'
        )

    def test_dry_run_logs_tag_and_target(self, capsys):
        mock_client = _make_client('v1.3.0', _RELEASE)
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            mirror_release.run(
                'v1.3.0', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
                dry_run=True,
            )
        out = capsys.readouterr().out
        assert 'v1.3.0' in out, f'dry_run log must mention the tag; got: {out!r}'
        assert _TARGET_REPO in out or 'dry-run' in out.lower(), (
            f'dry_run log must mention intent; got: {out!r}'
        )


class TestTokenFailure:
    """Scenario: Missing or invalid token causes workflow failure without
    credential exposure."""

    def test_missing_target_token_exits_nonzero(self):
        clean_env = {k: v for k, v in os.environ.items() if k != 'TARGET_REPO_TOKEN'}
        with patch.dict(os.environ, clean_env, clear=True), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO]):
            with pytest.raises(SystemExit) as exc_info:
                mirror_release.main()
        assert exc_info.value.code != 0, (
            'main() must exit non-zero when TARGET_REPO_TOKEN is absent'
        )

    def test_empty_target_token_exits_nonzero(self):
        with patch.dict(os.environ, {'TARGET_REPO_TOKEN': ''}), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO]):
            with pytest.raises(SystemExit) as exc_info:
                mirror_release.main()
        assert exc_info.value.code != 0, (
            'main() must exit non-zero when TARGET_REPO_TOKEN is empty'
        )

    def test_missing_target_token_error_to_stderr(self, capsys):
        clean_env = {k: v for k, v in os.environ.items() if k != 'TARGET_REPO_TOKEN'}
        with patch.dict(os.environ, clean_env, clear=True), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO]):
            with pytest.raises(SystemExit):
                mirror_release.main()
        err = capsys.readouterr().err
        assert 'TARGET_REPO_TOKEN' in err, (
            f'error message must name TARGET_REPO_TOKEN; got: {err!r}'
        )

    def test_missing_source_token_exits_nonzero(self):
        """main() must exit non-zero when GH_TOKEN and GITHUB_TOKEN are both absent."""
        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ('GH_TOKEN', 'GITHUB_TOKEN')
        }
        clean_env['TARGET_REPO_TOKEN'] = _TARGET_TOKEN
        with patch.dict(os.environ, clean_env, clear=True), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO]):
            with pytest.raises(SystemExit) as exc_info:
                mirror_release.main()
        assert exc_info.value.code != 0, (
            'main() must exit non-zero when GH_TOKEN and GITHUB_TOKEN are both absent'
        )

    def test_missing_source_token_error_to_stderr(self, capsys):
        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ('GH_TOKEN', 'GITHUB_TOKEN')
        }
        clean_env['TARGET_REPO_TOKEN'] = _TARGET_TOKEN
        with patch.dict(os.environ, clean_env, clear=True), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO]):
            with pytest.raises(SystemExit):
                mirror_release.main()
        err = capsys.readouterr().err
        assert 'GH_TOKEN' in err, (
            f'error message must name GH_TOKEN; got: {err!r}'
        )

    def test_tokens_not_exposed_in_http_error_output(self, capsys):
        """Neither token must appear in error output when the API call fails."""
        secret_source = 'super-secret-source-pat-12345'
        secret_target = 'super-secret-target-pat-67890'
        exc = urllib.error.HTTPError('/repos/x', 401, 'Unauthorized', {}, None)

        def raise_401(path):
            raise exc

        mock_client = MagicMock()
        mock_client.get.side_effect = raise_401

        with patch('mirror_release.GitHubClient', return_value=mock_client), \
             patch.dict(os.environ, {
                 'TARGET_REPO_TOKEN': secret_target,
                 'GH_TOKEN': secret_source,
             }), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO,
                                '--target-repo', _TARGET_REPO]):
            with pytest.raises(SystemExit) as exc_info:
                mirror_release.main()

        assert exc_info.value.code != 0
        captured = capsys.readouterr()
        assert secret_source not in captured.out, 'source token must not appear in stdout'
        assert secret_source not in captured.err, 'source token must not appear in stderr'
        assert secret_target not in captured.out, 'target token must not appear in stdout'
        assert secret_target not in captured.err, 'target token must not appear in stderr'


class TestTargetRepoResolution:
    """Scenario: --target-repo and MIRROR_TARGET_REPO control the mirror destination."""

    def test_target_repo_cli_flag_forwarded_to_run(self):
        """--target-repo CLI flag must be passed to run() as target_repo."""
        with patch.dict(os.environ, {
                 'TARGET_REPO_TOKEN': _TARGET_TOKEN,
                 'GH_TOKEN': _SOURCE_TOKEN,
             }), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO,
                                '--target-repo', 'custom/repo']), \
             patch('mirror_release.run', return_value=0) as mock_run:
            with pytest.raises(SystemExit) as exc_info:
                mirror_release.main()
        assert exc_info.value.code == 0
        call_args = mock_run.call_args
        assert call_args.args[2] == 'custom/repo', (
            f'expected target_repo=custom/repo; got {call_args.args!r}'
        )

    def test_mirror_target_repo_env_overrides_default(self):
        """MIRROR_TARGET_REPO env var must override the hardcoded default."""
        with patch.dict(os.environ, {
                 'TARGET_REPO_TOKEN': _TARGET_TOKEN,
                 'GH_TOKEN': _SOURCE_TOKEN,
                 'MIRROR_TARGET_REPO': 'custom/env-repo',
             }), \
             patch('sys.argv', ['mirror_release.py', '--tag', 'v1.3.0',
                                '--source-repo', _SOURCE_REPO]), \
             patch('mirror_release.run', return_value=0) as mock_run:
            with pytest.raises(SystemExit) as exc_info:
                mirror_release.main()
        assert exc_info.value.code == 0
        call_args = mock_run.call_args
        assert call_args.args[2] == 'custom/env-repo', (
            f'expected target_repo=custom/env-repo; got {call_args.args!r}'
        )


class TestTagRegex:
    """Unit tests for MINOR_TAG_RE to confirm the guard matches the spec."""

    @pytest.mark.parametrize('tag', ['v1.3.0', 'v0.1.0', 'v0.5.0', 'v2.1.0',
                                     'v10.20.0', 'v0.99.0'])
    def test_minor_tags_match(self, tag):
        assert mirror_release.MINOR_TAG_RE.match(tag), (
            f'MINOR tag {tag!r} must match'
        )

    @pytest.mark.parametrize('tag', ['v1.3.1', 'v2.0.0', 'v1.0.0', 'v0.0.1',
                                     'v1.0.1', '1.3.0', 'v1.3', 'v1.3.0.0'])
    def test_non_minor_tags_do_not_match(self, tag):
        assert not mirror_release.MINOR_TAG_RE.match(tag), (
            f'Non-MINOR tag {tag!r} must not match'
        )


def _release(tag, draft=False, prerelease=False):
    return {'tag_name': tag, 'draft': draft, 'prerelease': prerelease}


class TestLatestMinorDefault:
    """Scenario: with no tag given, the latest published full MINOR release is used."""

    def test_picks_highest_minor_ignoring_other_tags(self):
        client = MagicMock()
        client.get.return_value = [
            _release('v2.7.3'),
            _release('v2.7.0'),
            _release('v2.8.0'),
            _release('v3.0.0'),
            _release('v2.9.0', draft=True),
            _release('v2.10.0', prerelease=True),
            _release('v1.20.0'),
        ]
        assert mirror_release._latest_minor_tag(client, _SOURCE_REPO) == 'v2.8.0'

    def test_orders_numerically_not_lexically(self):
        client = MagicMock()
        client.get.return_value = [_release('v0.9.0'), _release('v0.10.0')]
        assert mirror_release._latest_minor_tag(client, _SOURCE_REPO) == 'v0.10.0'

    def test_returns_none_when_no_minor_release(self):
        client = MagicMock()
        client.get.return_value = [_release('v2.0.0'), _release('v2.0.1')]
        assert mirror_release._latest_minor_tag(client, _SOURCE_REPO) is None

    def test_run_without_tag_mirrors_latest_minor(self):
        mock_client = _make_client('v2.8.0', _RELEASE)
        base_get = mock_client.get.side_effect

        def get(path):
            if path.startswith(f'/repos/{_SOURCE_REPO}/releases?'):
                return [_release('v2.7.0'), _release('v2.8.0')]
            return base_get(path)

        mock_client.get.side_effect = get
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            rc = mirror_release.run(
                '', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert rc == 0
        posted = [c.args[0] for c in mock_client.post.call_args_list]
        assert f'/repos/{_TARGET_REPO}/releases' in posted

    def test_run_without_tag_and_no_minor_release_fails(self):
        mock_client = MagicMock()
        mock_client.get.return_value = [_release('v2.0.0')]
        with patch('mirror_release.GitHubClient', return_value=mock_client):
            rc = mirror_release.run(
                '', _SOURCE_REPO, _TARGET_REPO, _SOURCE_TOKEN, _TARGET_TOKEN,
            )
        assert rc == 1
        mock_client.post.assert_not_called()

    def test_main_tag_is_optional(self):
        with patch.dict(os.environ, {
                 'TARGET_REPO_TOKEN': _TARGET_TOKEN,
                 'GH_TOKEN': _SOURCE_TOKEN,
             }), \
             patch('sys.argv', ['mirror_release.py', '--source-repo', _SOURCE_REPO]), \
             patch('mirror_release.run', return_value=0) as mock_run:
            with pytest.raises(SystemExit) as exc_info:
                mirror_release.main()
        assert exc_info.value.code == 0
        assert mock_run.call_args.args[0] == ''
