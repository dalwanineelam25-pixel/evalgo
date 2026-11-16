"""GitLab and Jenkins gate templates (G6). Their scripts were also run against a live app: GO
passes, an unreachable EvalGo and other code fail (see the tracker row)."""

import re

import yaml

from evalgo.web.ci_api import GATE_SCRIPT, snippets


def test_the_gitlab_job_and_the_jenkinsfile_carry_the_same_fail_closed_gate():
    s = snippets("tiny-support", branch="release/2")
    script = GATE_SCRIPT.format(agent="tiny-support")
    job = yaml.safe_load(s.gitlab_ci)["evalgo-release-gate"]
    assert job["script"] == [script] and {"if": '$CI_COMMIT_BRANCH == "release/2"'} in job["rules"]
    body = re.search(r"sh '''(.*?)'''", s.jenkinsfile, re.S).group(1)
    assert body == script and "pipeline {" in s.jenkinsfile
    for text in (script,):
        assert "exit 1" in text and '"passed":true' in text and "fail closed" in text
