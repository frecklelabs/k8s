"""Synthetic API/process fixtures. Failure messages never include fixture values."""

import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("check", Path(__file__).with_name("check.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class Output(io.StringIO):
    def __init__(self):
        super().__init__()
        self.buffer = io.BytesIO()


class BackstopTest(unittest.TestCase):
    def exercise(self, change=False, scan_code=0, api_error=False, build_error=False,
                 kind="pull_request_target", group=None, author=1, commits=None, count=None,
                 queue=None, queue_method="SQUASH", second_queue=None, activity=None, head_repo=check.REPO):
        marker = "synthetic-forbidden-marker"
        pr = {"head": {"sha": "a" * 40, "ref": "renovate/fixture", "repo": {"full_name": head_repo}},
              "base": {"sha": "b" * 40, "ref": "main"},
              "title": "safe", "body": marker, "user": {"id": author},
              "commits": count if count is not None else len(commits or [])}
        statuses, commands, reads, descriptions, scanned = [], [], [], [], []
        queue_reads = 0

        def api(request, timeout):
            nonlocal queue_reads
            path = request.full_url.removeprefix("https://api.github.com")
            if "/statuses/" in path:
                status = json.loads(request.data)
                statuses.append(status["state"])
                descriptions.append(status["description"])
                data = {}
            else:
                reads.append(path)
                if path.endswith("/rules/branches/main"):
                    data = [{"type": "merge_queue", "parameters": {"merge_method": queue_method}}]
                elif path == "/graphql" and queue is not None:
                    queue_reads += 1
                    nodes = second_queue if second_queue is not None and queue_reads > 1 else queue
                    data = {"data": {"repository": {"mergeQueue": {"entries": {
                        "totalCount": len(nodes), "pageInfo": {"hasNextPage": False}, "nodes": nodes}}}}}
                elif path.endswith("/pulls/42") and not api_error:
                    data = copy.deepcopy(pr)
                    if reads.count(path) > 1 and change:
                        data["body"] = "edited"
                elif path.endswith("/pulls/43"):
                    data = {**pr, "user": {"id": 1}, "head": {"sha": "e" * 40}}
                elif path.endswith("/pulls/42/commits?per_page=100") and commits is not None:
                    data = commits
                elif path.endswith("/activity?ref=refs%2Fheads%2Frenovate%2Ffixture&direction=desc&per_page=100") and activity is not None:
                    data = activity
                else:
                    raise ValueError(marker)
            return contextlib.closing(io.BytesIO(json.dumps(data).encode()))

        def command(args, **kwargs):
            commands.append((args, kwargs))
            if args[0] == "go" and build_error:
                raise ValueError(marker)
            if "leakcheck" in args[0]:
                scanned.append(json.loads(Path(args[4]).read_text()))
                return subprocess.CompletedProcess(args, scan_code,
                    b"rule fixture in PR body line 0\n" if scan_code else b"", marker.encode())
            return subprocess.CompletedProcess(args, 0)

        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            if kind == "merge_group":
                event.write_text(json.dumps({"merge_group": group or {
                    "head_sha": "c" * 40, "base_sha": "d" * 40,
                    "base_ref": "refs/heads/main"}}))
            else:
                event.write_text('{"number": 42}')
            env = {"GITHUB_TOKEN": marker, "NEVER_LEAK_PATTERNS": marker,
                   "GITHUB_EVENT_NAME": kind,
                   "GITHUB_REPOSITORY": check.REPO, "GITHUB_EVENT_PATH": str(event),
                   "RUNNER_TEMP": tmp, "PATH": os.environ["PATH"]}
            output = Output()
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(check.urllib.request, "urlopen", api), \
                    patch.object(check.subprocess, "run", command), \
                    contextlib.redirect_stdout(output):
                result = check.main()
        if marker in output.getvalue() or marker.encode() in output.buffer.getvalue():
            self.fail("entrypoint echoed fixture")
        for args, kwargs in commands:
            if marker in " ".join(args):
                self.fail("command argument exposes fixture")
            if args[0] in ("go", "git") and marker in str(kwargs["env"]):
                self.fail("build or fetch inherited credential")
        self.last = (statuses, reads, commands)
        self.descriptions, self.scanned = descriptions, scanned
        return result, statuses

    def commit(self, sha="a" * 40, author=check.RENOVATE_ID, committer=check.WEB_FLOW_ID, verified=True):
        return {"sha": sha, "author": {"id": author}, "committer": {"id": committer},
                "commit": {"verification": {"verified": verified, "reason": "valid" if verified else "unsigned"}}}

    def branch_update(self, sha="a" * 40, actor=check.RENOVATE_ID, ref="refs/heads/renovate/fixture", kind="force_push"):
        return {"after": sha, "actor": {"id": actor}, "ref": ref, "activity_type": kind}

    def test_verified_renovate_skips_all_content(self):
        for committer in (check.RENOVATE_ID, check.WEB_FLOW_ID):
            result = self.exercise(author=check.RENOVATE_ID, commits=[self.commit(committer=committer)],
                                   activity=[self.branch_update()], scan_code=1)
            self.assertEqual(result, (0, ["pending", "success"]))
            self.assertEqual(self.descriptions[-1], check.SKIP_DESCRIPTION)
            self.assertEqual(self.last[2], [])

    def test_generic_web_flow_signature_requires_exact_bot_activity(self):
        for activity in (None, [], [self.branch_update(actor=2), self.branch_update()],
                         [self.branch_update(sha="b" * 40)], [self.branch_update(ref="refs/heads/other")],
                         [self.branch_update(kind="pr_merge")]):
            result = self.exercise(author=check.RENOVATE_ID, commits=[self.commit()], activity=activity, scan_code=1)
            self.assertEqual(result, (1, ["pending", "failure"]))
            self.assertEqual(len(self.scanned), 1)

    def test_activity_must_cover_each_commit_on_same_repository(self):
        commits = [self.commit(sha="f" * 40), self.commit()]
        updates = [self.branch_update(), self.branch_update(sha="f" * 40, kind="branch_creation")]
        for activity, repo, skips in ((updates, check.REPO, True), (updates[:1], check.REPO, False),
                                      (updates, "fork/fixture", False)):
            result = self.exercise(author=check.RENOVATE_ID, commits=commits, activity=activity, head_repo=repo, scan_code=1)
            self.assertEqual(result, (0, ["pending", "success"]) if skips else (1, ["pending", "failure"]))
            self.assertEqual(len(self.scanned), 0 if skips else 1)

    def test_ineligible_pr_still_fails_scan(self):
        for options in ({"author": 2, "commits": [self.commit()]},
                        {"commits": [self.commit(sha="f" * 40, author=2), self.commit()]},
                        {"commits": [self.commit(committer=2)]},
                        {"commits": [self.commit(verified=False)]},
                        {"commits": None, "count": 1},
                        {"commits": [self.commit()], "count": 2},
                        {"commits": [self.commit(sha="f" * 40)]}):
            result = self.exercise(scan_code=1, activity=[self.branch_update()], **({"author": check.RENOVATE_ID} | options))
            self.assertEqual(result, (1, ["pending", "failure"]))
            self.assertEqual(len(self.scanned), 1)
            self.assertEqual(self.scanned[0]["skip_commits"], [])

    def test_success(self):
        result, statuses = self.exercise()
        self.assertTrue(result == 0 and statuses == ["pending", "success"], "status lifecycle")

    def test_fail_closed(self):
        for options in ({"change": True}, {"scan_code": 1}, {"scan_code": 2},
                        {"scan_code": -9}, {"build_error": True}):
            result, statuses = self.exercise(**options)
            self.assertTrue(result == 1 and statuses == ["pending", "failure"], "failure lifecycle")

    def test_api_error_no_echo(self):
        result, statuses = self.exercise(api_error=True)
        self.assertTrue(result == 1 and statuses == [], "API error must fail")

    def test_merge_group_success(self):
        result, statuses = self.exercise(kind="merge_group")
        _, reads, commands = self.last
        self.assertTrue(result == 0 and statuses == ["pending", "success"], "group lifecycle")
        self.assertTrue(not any("/pulls/" in path for path in reads), "unassociated group reads no PR")
        scan = [args for args, _ in commands if "leakcheck" in args[0]]
        self.assertTrue(scan and scan[0][2:4] == ["d" * 40, "c" * 40], "group range")

    def test_merge_group_skips_only_associated_renovate_squash(self):
        def entry(number, source, squash, previous):
            return {"pullRequest": {"number": number, "headRefOid": source * 40, "baseRefName": "main"},
                    "headCommit": {"oid": squash * 40}, "baseCommit": {"oid": previous * 40}}

        queue = [entry(42, "a", "f", "d"), entry(43, "e", "c", "f")]
        options = {"kind": "merge_group", "queue": queue, "author": check.RENOVATE_ID,
                   "commits": [self.commit()], "activity": [self.branch_update()], "scan_code": 1}
        result = self.exercise(**options)
        self.assertEqual(result, (1, ["pending", "failure"]))
        self.assertEqual(self.scanned[0]["skip_commits"], ["f" * 40])
        for override in ({"queue": queue[1:]}, {"queue_method": "REBASE"}, {"second_queue": queue[1:]}, {"activity": []},
                         {"queue": [entry(42, "b", "f", "d"), queue[1]]}):
            result = self.exercise(**(options | override))
            self.assertEqual(result, (1, ["pending", "failure"]))
            self.assertEqual(self.scanned[0]["skip_commits"], [])

    def test_merge_group_fail_closed(self):
        for options in ({"scan_code": 1}, {"scan_code": 2}, {"scan_code": -9},
                        {"build_error": True}):
            result, statuses = self.exercise(kind="merge_group", **options)
            self.assertTrue(result == 1 and statuses == ["pending", "failure"], "group failure")

    def test_merge_group_rejects_bad_event(self):
        good = {"head_sha": "c" * 40, "base_sha": "d" * 40, "base_ref": "refs/heads/main"}
        for change in ({"base_ref": "refs/heads/other"}, {"head_sha": "c" * 39},
                       {"base_sha": None}, {"head_sha": 7}):
            result, statuses = self.exercise(kind="merge_group", group={**good, **change})
            self.assertTrue(result == 1 and statuses == [], "bad group must fail without status")

    def test_unknown_event(self):
        result, statuses = self.exercise(kind="push")
        self.assertTrue(result == 1 and statuses == [], "unknown event must fail")


if __name__ == "__main__":
    unittest.main()
