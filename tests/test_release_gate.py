import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import types
import unittest
from unittest import mock


WORKFLOWS = Path(__file__).resolve().parents[1] / '.github/workflows'
COMMIT, OLD_TAG = 'a' * 40, 'b' * 40
BRANCH, CHECK_NAME = 'releases/v7.0.2', '1ES private-cluster release gate'
ENVIRONMENT = {
    'CANDIDATE_REPOSITORY': 'Azure/k8s-deploy', 'CANDIDATE_BRANCH': BRANCH,
    'CANDIDATE_COMMIT': COMMIT, 'CANDIDATE_VERSION': 'v7.0.2',
    'REQUIRED_CHECK_NAME': CHECK_NAME, 'REQUIRED_CHECK_APP_ID': '123',
    'CHECK_TIMEOUT_MINUTES': '90',
}
GIT_STUB = r"""#!/bin/sh
printf '%s\n' "$*" >> "$GIT_LOG"
case "$1" in
  ls-remote)
    if [ "$2" = --refs ]; then
      [ "$LOOKUP_EXIT" = 0 ] || exit "$LOOKUP_EXIT"
      [ -z "$OLD_TAG" ] || printf '%s\trefs/tags/v7\n' "$OLD_TAG"
    else printf '%s\trefs/heads/releases/v7.0.2\n' "$BRANCH_SHA"; fi ;;
  rev-parse) printf '%s\n' "$VERSION_SHA" ;;
  fetch|config|tag) ;;
  show-ref) exit "$LOCAL_TAG_EXIT" ;;
  push) exit "$PUSH_EXIT" ;;
  *) exit 99 ;;
esac
exit 0
"""


def load_gate():
    source = (WORKFLOWS / 'release_js_project.yaml').read_text().split("python3 - <<'PY'\n", 1)[1]
    source = re.split(r'\n +PY(?:\n|$)', source, maxsplit=1)[0]
    module = types.ModuleType('release_gate')
    exec(compile(textwrap.dedent(source), 'release_gate', 'exec'), module.__dict__)
    return module


def check_run(identifier=1, **change):
    return {
        'id': identifier, 'app': {'id': 123}, 'head_sha': COMMIT, 'name': CHECK_NAME,
        'status': 'completed', 'conclusion': 'success', 'html_url': f'https://github.com/checks/{identifier}',
        **change,
    }


def run_shell(filename, marker, **values):
    step = (WORKFLOWS / filename).read_text().split(marker, 1)[1]
    script = step.split('        run: |\n', 1)[1].split('\n      - ', 1)[0]
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / 'git').write_text(GIT_STUB)
        (root / 'git').chmod(0o755)
        output, log = root / 'output', root / 'calls'
        env = {
            **os.environ, 'PATH': str(root) + os.pathsep + os.environ['PATH'],
            'GITHUB_OUTPUT': str(output), 'GIT_LOG': str(log),
            'INPUT_BRANCH': f'refs/heads/{BRANCH}', 'EXPECTED_COMMIT': COMMIT,
            'RELEASE_BRANCH': BRANCH, 'CANDIDATE_COMMIT': COMMIT, 'RELEASE_VERSION': 'v7.0.2',
            'BRANCH_SHA': COMMIT, 'VERSION_SHA': COMMIT, 'OLD_TAG': OLD_TAG,
            'LOOKUP_EXIT': '0', 'PUSH_EXIT': '0', 'LOCAL_TAG_EXIT': '1', **values,
        }
        result = subprocess.run(['bash', '-c', textwrap.dedent(script)], cwd=root, env=env,
                                capture_output=True, text=True, timeout=10)
        return result, output.read_text() if output.exists() else '', log.read_text().splitlines() if log.exists() else []


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.gate = load_gate()

    def run_gate(self, checks, refs=None, after=None, clock=(0, 1, 6000, 6001)):
        references = iter(refs) if refs else None
        responses = iter([checks, after]) if after is not None else None

        def api(endpoint, paginate=False):
            if '/git/ref/' in endpoint:
                return {'object': {'type': 'commit', 'sha': next(references) if references else COMMIT}}
            self.assertTrue(paginate)
            self.assertIn(f'/commits/{COMMIT}/check-runs?', endpoint)
            current = next(responses) if responses else checks
            return [{'check_runs': [check]} for check in current] or [{'check_runs': []}]

        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / 'summary'
            with (
                mock.patch.dict(os.environ, {**ENVIRONMENT, 'GITHUB_STEP_SUMMARY': str(summary)}, clear=True),
                mock.patch.object(self.gate, 'api', side_effect=api),
                mock.patch.object(self.gate.time, 'monotonic', side_effect=clock),
                mock.patch.object(self.gate.time, 'sleep') as sleep,
            ):
                self.gate.main()
            return summary.read_text(), sleep.call_count

    def test_trusted_success_is_found_across_pages(self):
        summary, _ = self.run_gate([check_run(99, app={'id': 999}), check_run(2)])
        self.assertIn(COMMIT, summary)
        self.assertIn('https://github.com/checks/2', summary)

    def test_untrusted_missing_or_newer_unsuccessful_results_cannot_publish(self):
        for checks, error in [
            ([check_run(app={'id': 999})], TimeoutError),
            ([check_run(name='another check')], TimeoutError),
            ([check_run(head_sha='b' * 40)], TimeoutError), ([], TimeoutError),
            ([check_run(), check_run(2, conclusion='failure')], ValueError),
            ([check_run(), check_run(2, conclusion='cancelled')], ValueError),
            ([check_run(), check_run(2, status='in_progress', conclusion=None)], TimeoutError),
        ]:
            with self.subTest(checks=checks), self.assertRaises(error):
                self.run_gate(checks)

    def test_branch_movement_after_success_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            self.run_gate([check_run()], refs=[COMMIT, COMMIT, 'b' * 40])

    def test_pending_result_can_complete_successfully(self):
        _, sleeps = self.run_gate([check_run(status='in_progress', conclusion=None)],
                                  after=[check_run()], clock=[0, 1, 2, 3])
        self.assertEqual(sleeps, 1)

    def test_invalid_configuration_fails_before_api_access(self):
        for change in [
            {'REQUIRED_CHECK_APP_ID': '0'}, {'REQUIRED_CHECK_NAME': ''},
            {'CANDIDATE_COMMIT': 'main'}, {'CHECK_TIMEOUT_MINUTES': '0'},
            {'CANDIDATE_VERSION': 'v7.0.2-rc.1', 'CANDIDATE_BRANCH': 'releases/v7.0.2-rc.1'},
        ]:
            with (self.subTest(change=change), mock.patch.dict(os.environ, {**ENVIRONMENT, **change}, clear=True),
                  mock.patch.object(self.gate, 'api') as api, self.assertRaises(ValueError)):
                self.gate.main()
            api.assert_not_called()

    def test_api_errors_cannot_turn_into_success(self):
        with (mock.patch.object(self.gate.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'gh')),
              self.assertRaises(subprocess.CalledProcessError)):
            self.gate.wait_for_check('Azure/k8s-deploy', BRANCH, COMMIT, CHECK_NAME, 123, 3)


class PublicationTests(unittest.TestCase):
    def permits_publication(self, enabled=False, result='skipped', prepared='success', cancelled=False, exists='false'):
        block = (WORKFLOWS / 'release_js_project.yaml').read_text().split('  createRelease:\n', 1)[1]
        condition = block.split('    if: >-\n', 1)[1].split('\n    uses:', 1)[0].strip()[3:-2]
        self.assertIn('always()', condition)
        expression = ' '.join(condition.splitlines()).replace('&&', ' and ').replace('||', ' or ').replace('!cancelled()', 'not cancelled()')
        ns = types.SimpleNamespace
        return eval(expression.strip(), {'__builtins__': {}}, {
            'always': lambda: True,
            'cancelled': lambda: cancelled,
            'inputs': ns(checkName=CHECK_NAME if enabled else '', checkAppId=123 if enabled else 0),
            'needs': ns(checkVersion=ns(outputs=ns(exists=exists)), createBranch=ns(result=prepared),
                        checkCandidate=ns(result=result)),
        })

    def test_gate_is_opt_in_without_requesting_permissions_from_default_callers(self):
        text = (WORKFLOWS / 'release_js_project.yaml').read_text()
        self.assertIn('      checkName:\n        required: false\n        default: ""', text)
        self.assertIn('      checkAppId:\n        required: false\n        default: 0', text)
        gate = text.split('  checkCandidate:\n', 1)[1].split('  createRelease:\n', 1)[0]
        self.assertNotIn('\n    permissions:', gate)

    def test_workflow_allows_default_callers_and_requires_an_enabled_gate_to_succeed(self):
        self.assertTrue(self.permits_publication())
        self.assertTrue(self.permits_publication(enabled=True, result='success'))
        for change in [
            {'enabled': True, 'result': 'skipped'}, {'enabled': True, 'result': 'failure'},
            {'enabled': True, 'result': 'cancelled'}, {'cancelled': True},
            {'prepared': 'failure'}, {'exists': 'true'},
        ]:
            with self.subTest(change=change):
                self.assertFalse(self.permits_publication(**change))

    def test_version_tag_binding_and_legacy_normalization(self):
        for change, expected in [
            ({'EXPECTED_COMMIT': ''}, f'commit={BRANCH}\n'), ({}, f'commit={COMMIT}\n'),
            ({'BRANCH_SHA': 'c' * 40}, ''), ({'PUSH_EXIT': '1'}, ''),
        ]:
            with self.subTest(change=change):
                result, output, calls = run_shell('create_release.yaml', '      - id: normalize\n', **change)
                self.assertEqual(result.returncode == 0, bool(expected), result.stderr)
                self.assertEqual(output, expected)
                should_push = change.get('EXPECTED_COMMIT', COMMIT) and change.get('BRANCH_SHA', COMMIT) == COMMIT
                self.assertEqual([call for call in calls if call.startswith('push ')],
                                 [f'push origin {COMMIT}:refs/tags/v7.0.2'] if should_push else [])

    def test_major_tag_update_uses_one_guarded_push_and_never_deletes_the_remote_ref(self):
        for change in [{}, {'LOCAL_TAG_EXIT': '0'}, {'OLD_TAG': ''}, {'PUSH_EXIT': '1'}]:
            with self.subTest(change=change):
                result, _, calls = run_shell('release_js_project.yaml', '      - name: update validated major tag\n', **change)
                previous = change.get('OLD_TAG', OLD_TAG)
                self.assertEqual([call for call in calls if call.startswith('push ')],
                                 [f'push --force-with-lease=refs/tags/v7:{previous} origin refs/tags/v7:refs/tags/v7'])
                self.assertEqual(result.returncode == 0, 'PUSH_EXIT' not in change, result.stderr)

    def test_major_tag_mismatches_and_lookup_errors_stop_before_push(self):
        for change in [{'BRANCH_SHA': 'c' * 40}, {'VERSION_SHA': 'c' * 40}, {'LOOKUP_EXIT': '1'}]:
            with self.subTest(change=change):
                result, _, calls = run_shell('release_js_project.yaml', '      - name: update validated major tag\n', **change)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(call.startswith('push ') for call in calls))


if __name__ == '__main__':
    unittest.main()
