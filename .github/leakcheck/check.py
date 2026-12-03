"""Trusted-base entrypoint; untrusted repository objects are never executed."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.parse
import urllib.request

CONTEXT = "Public leak backstop"
REPO = "frecklelabs/k8s"
RENOVATE_ID = 353634940
WEB_FLOW_ID = 19864447
SKIP_DESCRIPTION = "Skipped: Renovate-only PR"
QUEUE_QUERY = """query {
  repository(owner: "frecklelabs", name: "k8s") {
    mergeQueue(branch: "main") {
      entries(first: 100) {
        totalCount
        pageInfo { hasNextPage }
        nodes {
          baseCommit { oid }
          headCommit { oid }
          pullRequest { number headRefOid baseRefName }
        }
      }
    }
  }
}"""


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def renovate_activity(api, head, shas):
    if head["repo"]["full_name"] != REPO or not head["ref"]:
        return False
    ref = "refs/heads/" + head["ref"]
    query = urllib.parse.urlencode({"ref": ref, "direction": "desc", "per_page": 100})
    records = api("/activity?" + query)
    if not isinstance(records, list) or not records or records[0]["after"] != head["sha"]:
        return False
    evidence = {}
    for record in records:
        if record["ref"] == ref and record["after"] in shas:
            evidence.setdefault(record["after"], record["actor"]["id"] == RENOVATE_ID and
                                record["activity_type"] in ("push", "force_push", "branch_creation"))
    return all(evidence.get(sha) is True for sha in shas)


def renovate_pr(api, number, pr):
    try:
        if pr["user"]["id"] != RENOVATE_ID or pr["base"]["ref"] != "main":
            return False
        count = pr["commits"]
        if type(count) is not int or not 1 <= count <= 100:
            return False
        commits = api(f"/pulls/{number}/commits?per_page=100")
        if not isinstance(commits, list) or len(commits) != count or commits[-1]["sha"] != pr["head"]["sha"]:
            return False
        shas = {entry["sha"] for entry in commits}
        if len(shas) != count or not all(map(valid_sha, shas)):
            return False
        for entry in commits:
            if entry["author"]["id"] != RENOVATE_ID or entry["committer"]["id"] not in (RENOVATE_ID, WEB_FLOW_ID):
                return False
            verification = entry["commit"]["verification"]
            if verification["verified"] is not True or verification["reason"] != "valid":
                return False
        if not renovate_activity(api, pr["head"], shas):
            return False
        current = api(f"/pulls/{number}")
        return all(current[key] == pr[key] for key in ("head", "base", "user", "commits"))
    except Exception:
        return False


def queue_chain(api, graphql, base, head):
    rules = api("/rules/branches/main")
    methods = [rule["parameters"]["merge_method"] for rule in rules if rule["type"] == "merge_queue"]
    if methods != ["SQUASH"]:
        return {}
    result = graphql(QUEUE_QUERY)
    queue = result["data"]["repository"]["mergeQueue"]
    entries = queue["entries"]
    nodes = entries["nodes"]
    if (result.get("errors") or not isinstance(nodes, list) or
            entries["pageInfo"]["hasNextPage"] is not False or len(nodes) != entries["totalCount"]):
        return {}
    by_commit = {}
    seen_numbers = set()
    for node in nodes:
        if not node["headCommit"]:
            continue
        pr = node["pullRequest"]
        squash, previous = node["headCommit"]["oid"], node["baseCommit"]["oid"]
        number, source = pr["number"], pr["headRefOid"]
        if (not all(map(valid_sha, (squash, previous, source))) or type(number) is not int or number <= 0 or
                squash in by_commit or number in seen_numbers or pr["baseRefName"] != "main" or squash == source):
            return {}
        by_commit[squash] = (previous, number, source)
        seen_numbers.add(number)
    chain = {}
    while head != base:
        if head in chain or head not in by_commit:
            return {}
        chain[head] = by_commit[head]
        head = by_commit[head][0]
    return chain


def renovate_squashes(api, graphql, base, head):
    try:
        entries = queue_chain(api, graphql, base, head)
        eligible = []
        for squash, (_, number, source) in entries.items():
            try:
                pr = api(f"/pulls/{number}")
                if pr["head"]["sha"] == source and renovate_pr(api, number, pr):
                    eligible.append(squash)
            except Exception:
                continue
        if not eligible:
            return []
        return eligible if queue_chain(api, graphql, base, head) == entries else []
    except Exception:
        return []


def main():
    head = None
    token = os.environ["GITHUB_TOKEN"]

    def request_json(path, data=None):
        request = urllib.request.Request(
            "https://api.github.com" + path,
            data=None if data is None else json.dumps(data).encode(),
            headers={"Authorization": "Bearer " + token,
                     "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def api(path, data=None):
        return request_json("/repos/" + REPO + path, data)

    def graphql(query):
        return request_json("/graphql", {"query": query})

    def status(state, description=None):
        api("/statuses/" + head, {"state": state, "context": CONTEXT,
            "description": description or "Trusted public content scan: " + state})

    def snapshot(pr):
        return (pr["head"]["sha"], pr["base"]["sha"], pr["title"], pr["body"])

    try:
        if os.environ["GITHUB_REPOSITORY"] != REPO:
            raise ValueError()
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        kind = os.environ["GITHUB_EVENT_NAME"]
        if kind == "pull_request_target":
            number = event["number"]
            if type(number) is not int or number <= 0:
                raise ValueError()
            pr = api("/pulls/" + str(number))
            candidate, base, title, body = snapshot(pr)
        elif kind == "merge_group":
            group = event["merge_group"]
            if group["base_ref"] != "refs/heads/main":
                raise ValueError()
            pr, candidate, base, title, body = None, group["head_sha"], group["base_sha"], "", ""
        else:
            raise ValueError()
        if not all(map(valid_sha, (candidate, base))):
            raise ValueError()
        head = candidate
        status("pending")
        if pr is not None and renovate_pr(api, number, pr):
            status("success", SKIP_DESCRIPTION)
            return 0
        skipped = renovate_squashes(api, graphql, base, head) if kind == "merge_group" else []
        subprocess.run(["go", "build", "-o", str(Path(os.environ["RUNNER_TEMP"]) / "leakcheck"),
                        ".github/leakcheck/main.go", ".github/leakcheck/matcher.go"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={"PATH": os.environ["PATH"], "HOME": "/nonexistent",
                            "GOENV": "off", "GOTOOLCHAIN": "local", "GO111MODULE": "off",
                            "GOCACHE": str(Path(os.environ["RUNNER_TEMP"]) / "go-cache")},
                       timeout=180)
        # Do not use fork URLs, checkout the head, install PR dependencies,
        # restore PR caches or consume artifacts created by untrusted jobs.
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "fetch",
                        "--no-tags", "https://github.com/" + REPO + ".git", head, base],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={"PATH": os.environ["PATH"], "HOME": "/nonexistent",
                            "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"},
                       timeout=180)
        metadata = Path(os.environ["RUNNER_TEMP"]) / "public-pr.json"
        metadata.write_text(json.dumps({"title": title, "body": body, "skip_commits": skipped}))
        result = subprocess.run([str(Path(os.environ["RUNNER_TEMP"]) / "leakcheck"),
                                 os.getcwd(), base, head, str(metadata)],
                                capture_output=True, timeout=180,
                                env={"PATH": os.environ["PATH"],
                                     "NEVER_LEAK_PATTERNS": os.environ.get("NEVER_LEAK_PATTERNS", "")})
        # Even scanner crashes cannot expose runtime diagnostics or input.
        if result.returncode in (1, 2):
            sys.stdout.buffer.write(result.stdout)
        if result.returncode != 0:
            raise ValueError()
        if pr is not None and snapshot(api("/pulls/" + str(number))) != snapshot(pr):
            raise ValueError()
        status("success")
        return 0
    except Exception:
        print("rule scan-error in backstop line 0")
        if head is not None:
            try:
                status("failure")
            except Exception:
                pass  # A pending/missing status still blocks required-status merge.
        return 1


if __name__ == "__main__":
    sys.exit(main())
