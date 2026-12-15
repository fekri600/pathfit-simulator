"""Check the branch name and new commit messages against the project naming rules.

Runs in GitLab CI and GitHub Actions, and locally against origin/<default branch>.
The types match the publication checker's commit-message and branch rules.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

TYPES = ("feat", "fix", "docs", "refactor", "test", "chore")
PROTECTED = {"main"}
DESCRIPTION = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SCOPE = re.compile(r"[a-z][a-z0-9-]*")
ZERO = re.compile(r"0+")
RULES = f"""Naming rules:
  Branch:  <type>/<short-description>, lowercase words joined by single hyphens,
           for example fix/off-by-one. main is exempt.
  Commit:  <type>(<scope>): <summary>, a blank line, then a description of why
           the change is needed. The scope is lowercase, such as cli or docs, and
           the summary has no closing period. Merge commits are not checked.
  Types:   {", ".join(TYPES)}"""


def branch_problems(name):
    """Return the reasons a branch name breaks the rule; empty when it is valid."""
    if name in PROTECTED:
        return []
    if "/" not in name:
        return [f"it has no type prefix; start it with one of {', '.join(TYPES)} and a slash, for example fix/{_slug(name)}"]
    kind, description = name.split("/", 1)
    problems = []
    if kind not in TYPES:
        problems.append(f'the type "{kind}" is not one of {", ".join(TYPES)}{_case_hint(kind)}')
    if not description:
        problems.append("the description after the slash is empty")
    elif not DESCRIPTION.fullmatch(description):
        problems.append(f'the description "{description}" must use only lowercase letters, digits and single hyphens between words, for example {_slug(description)}')
    return problems


def commit_problems(message):
    """Return the reasons a commit message breaks the rule; empty when it is valid."""
    lines = [line for line in message.splitlines() if not line.startswith("#")]
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or not lines[0].strip():
        return ["the message is empty"]
    problems = []
    match = re.fullmatch(r"([^(:\s]+)(?:\(([^)]*)\))?(:)?( ?)(.*)", lines[0])
    kind, scope, colon, space, summary = match.groups() if match else (None, None, None, "", "")
    if kind is None or colon is None:
        problems.append("the first line must start with <type>(<scope>): followed by a summary")
    else:
        if kind not in TYPES:
            problems.append(f'the type "{kind}" is not one of {", ".join(TYPES)}{_case_hint(kind)}')
        if scope is None:
            problems.append(f"the scope is missing; write {kind}(<scope>): with the affected area, for example {kind}(cli):")
        elif not SCOPE.fullmatch(scope):
            problems.append(f'the scope "{scope}" must be lowercase letters, digits or hyphens, starting with a letter')
        if not space:
            problems.append("put one space after the colon")
        if not summary.strip():
            problems.append("the summary after the colon is empty")
        elif summary.rstrip().endswith("."):
            problems.append("remove the period at the end of the summary")
    if len(lines) < 2:
        problems.append("add a blank line after the first line, then a description that explains why the change is needed")
        return problems
    if lines[1].strip():
        problems.append("add a blank line after the first line")
    if not any(line.strip() for line in lines[2:]):
        problems.append("add a description below the blank line that explains why the change is needed")
    return problems


def _case_hint(kind):
    return f' (use "{kind.lower()}")' if kind.lower() in TYPES else ""


def _slug(text):
    return "-".join(re.findall(r"[a-z0-9]+", text.lower())) or "short-description"


def _git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def _github_event(env):
    try:
        with open(env["GITHUB_EVENT_PATH"], encoding="utf-8") as stream:
            return json.load(stream)
    except (KeyError, OSError, ValueError):
        return {}


def pipeline_context(env):
    """Return (branch or None for a tag, base commit or None, head commit, default branch)."""
    if env.get("GITHUB_ACTIONS"):
        event = _github_event(env)
        default = (event.get("repository") or {}).get("default_branch") or "main"
        if env.get("GITHUB_REF_TYPE") == "tag":
            return None, None, "HEAD", default
        pull = event.get("pull_request") or {}
        branch = env.get("GITHUB_HEAD_REF") or env.get("GITHUB_REF_NAME", "")
        base = (pull.get("base") or {}).get("sha") or event.get("before")
        head = (pull.get("head") or {}).get("sha") or env.get("GITHUB_SHA", "HEAD")
        # A rewritten tip can disappear from the fetched history. Check the whole branch.
        if env.get("GITHUB_EVENT_NAME") == "push" and event.get("forced") and branch != default:
            base = None
        return branch, base, head, default
    default = env.get("CI_DEFAULT_BRANCH", "main")
    if env.get("CI_COMMIT_TAG"):
        return None, None, "HEAD", default
    branch = env.get("CI_MERGE_REQUEST_SOURCE_BRANCH_NAME") or env.get("CI_COMMIT_BRANCH")
    if not branch and not env.get("CI"):
        branch = _git("branch", "--show-current").strip()
    base = env.get("CI_MERGE_REQUEST_DIFF_BASE_SHA") or env.get("CI_COMMIT_BEFORE_SHA")
    return branch or "", base, env.get("CI_COMMIT_SHA", "HEAD"), default


def commit_range(base, head, default, env):
    """The new commits: from base, or, for a new branch, from where it left the default branch."""
    if not base or ZERO.fullmatch(base):
        if env.get("CI") and not env.get("GITHUB_ACTIONS"):
            subprocess.run(["git", "fetch", "--quiet", "origin", f"+refs/heads/{default}:refs/remotes/origin/{default}"], check=False, capture_output=True)
        base = _git("merge-base", f"origin/{default}", head).strip()
    return f"{base}..{head}"


def main(env=os.environ):
    branch, base, head, default = pipeline_context(env)
    if branch is None:
        print("Tag pipeline: branch and commit names are not checked.")
        return 0
    failed = False
    problems = branch_problems(branch)
    if problems:
        failed = True
        print(f'Branch name "{branch}" does not follow the naming rule <type>/<short-description>:')
        print("".join(f"  - {problem}\n" for problem in problems), end="")
        print("  Rename it with: git branch -m <new-name>, then push the new name.\n")
    else:
        print(f'Branch name "{branch}": OK')
    try:
        commits = _git("rev-list", "--no-merges", "--reverse", commit_range(base, head, default, env)).split()
    except subprocess.CalledProcessError:
        print("Cannot check commit names. Fetch the full branch and default branch history.", file=sys.stderr)
        return 1
    bad = 0
    for commit in commits:
        message = _git("log", "-1", "--format=%B", commit)
        problems = commit_problems(message)
        if problems:
            failed, bad = True, bad + 1
            subject = message.strip().splitlines()[0] if message.strip() else ""
            print(f'Commit {commit[:8]} "{subject}" does not follow the message rule <type>(<scope>): <summary>:')
            print("".join(f"  - {problem}\n" for problem in problems), end="")
            print("  Fix it with: git commit --amend for the last commit, or git rebase -i for older ones.\n")
    print(f"{len(commits) - bad} of {len(commits)} new commit message(s): OK")
    if failed:
        print("\n" + RULES)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
