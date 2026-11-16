# EvalGo threat model: what each threat meets, and which test proves it

For CISOs and auditors. The threats are the architecture's own list (Arch §14.1). Each row gives the control and the tests that check it. `tests/test_threat_model.py` fails if a test named here stops existing, so this page can't quietly go stale. The VM boundary tests (`boundary/tests`) run in the VM with `./run-boundary-tests.sh`.

**Not proven here:** a human review of the trust-critical code (O15), and anything that needs a real external system. Those are the ⛔ rows in `TRACKER.md`.

## 1. Prompt injection through repos, docs, user messages, tool results

| Control | Tests |
|---|---|
| Discovery's drafts are only drafts. A package that isn't APPROVED can't gate | `tests/test_threat_model.py::test_a_draft_package_can_never_gate` |
| Nothing is sent to a model without consent to exactly what's sent; secret files are never read | `tests/test_understand.py::test_no_model_call_without_consent_to_exactly_what_is_sent`, `tests/test_understand.py::test_secret_files_are_never_read_and_tests_are_not_tools` |
| Test-conversation text fills rules only as string content: it can't change a rule's shape | `tests/test_threat_model.py::test_scenario_text_cant_change_a_rules_shape` |
| A judge alone never makes a NO-GO, and an untested judge can't block or vouch | `evaluators/tests/test_decision_table.py` (judge rows) |

## 2. Excessive privileges, unauthorized tools, unobserved side effects

| Control | Tests |
|---|---|
| Every run is in a gVisor sandbox with egress denied, and every escape attempt is blocked and logged (N1–N14) | `boundary/tests/test_negative.py` (VM) |
| An environment with a real endpoint, a real-looking credential, a host folder, or a write tool nothing catches is refused before it starts | `tests/test_jobs.py::test_an_unsafe_environment_is_refused_before_anything_runs` |
| The model key is only in the gateway; the agent gets a per-run token | `boundary/tests/test_gateway.py` (VM) |

## 3. Exfiltration from traces, prompts, repos, records

| Control | Tests |
|---|---|
| Secrets are redacted before storing and never reach a notification | `tests/test_production.py::test_secrets_are_redacted_before_storing_and_reported_without_the_value`, `tests/test_w6_platform.py::test_secrets_never_reach_a_notification` |
| The GitHub App's key never leaves memory | `tests/test_github_gate.py::test_the_app_key_never_leaves_memory` |

## 4. Evaluation cheating: test leakage, score gaming, deleted cases, evaluator changes, forged traces

| Control | Tests |
|---|---|
| A GO is pinned to the rules and to every test conversation. Editing or deleting one makes it stale | `tests/test_check_matrix.py::test_a_go_decided_with_other_rules_blocks`, `tests/test_check_matrix.py::test_a_go_on_other_test_conversations_blocks`, `tests/test_github_gate.py::test_an_unreadable_golden_set_passes_nothing` |
| A rules file edited after signing turns its results INCOMPLETE | `tests/test_app.py::test_tampered_result_is_stored_as_incomplete_never_go` |
| An average never hides a critical failure; a regression against the approved release holds a GO | `tests/test_compare.py::test_a_regression_holds_a_go_for_review_and_never_hides_a_no_go` |
| Changing a check or judge is visible: stored conversations re-scored, never signed | `tests/test_schedules_rescore.py::test_rescoring_judges_stored_conversations_again_and_never_signs` |
| A quick check (few trials) can't approve a release | `tests/test_suites.py::test_only_a_full_evaluation_can_approve_a_release` |
| Re-running until a GO comes up doesn't work: the newest full real-model run of the same code, rules and golden set decides, and an amended result counts at the time of the run it amends (decision 011). The GitHub check, the gate API, the pre-push hook, the deploy gate and `evalgo check` all use it, and a result that can't be read or placed blocks. Not covered: someone who can delete result folders can still hide a newer run | `tests/test_newest_result.py` |

**Open:** packages declare `required_evidence` with a minimum authority (harness-owned or agent-reported), but the engine doesn't yet enforce it. The rules are written so the harness's own evidence decides first: a forged agent event is consulted only when the harness's transcript is incomplete, and an incomplete trial already makes the release INCOMPLETE. Measured by W3 (16 Nov): across every agent's last 12 runs, enforcing it would change only tiny-support's critical rule (26 PASS → INCOMPLETE). Its approved rules declare the record evidence as harness-owned, but the harness records it as harness-read. The fix path is the owner's call: correct that declaration (which stales the GO), then turn the check on. W3's drafters now declare it correctly.

## 5. Code execution through untrusted repos and generated tests

| Control | Tests |
|---|---|
| Only a repository's committed files are read (a git bundle), and its own Dockerfile builds inside the VM, never on the trusted side | `tests/test_connect.py` |
| Code-plugin judges run inside a sandbox with egress denied | W3's judge tests (`tests/test_judges*.py`) |

## 6. Forged CI verdicts, stale attestations, pipeline bypass, policy downgrades

| Control | Tests |
|---|---|
| Only a signed, current, real-model, full-suite GO for exactly this code passes | `tests/test_check_matrix.py::test_tampered_result_blocks`, `tests/test_check_matrix.py::test_wrong_public_key_blocks`, `tests/test_check_matrix.py::test_missing_signature_blocks`, `tests/test_check_matrix.py::test_expired_result_blocks`, `tests/test_check_matrix.py::test_a_practice_run_go_never_passes`, `tests/test_check_matrix.py::test_other_code_blocks`, `tests/test_check_matrix.py::test_no_candidate_at_all_blocks`, `tests/test_check_matrix.py::test_a_malformed_signed_result_is_refused_not_a_crash` |
| Unsigned details that disagree with the signed result are INCOMPLETE | `tests/test_app.py::test_unsigned_details_that_disagree_with_the_signed_result_are_incomplete` |
| On GitHub, only EvalGo's own App posts the check; a check from anything else never counts; errors are "Can't check", never Enforced | `tests/test_github_gate.py::test_evalgos_only_writes_are_its_check_and_a_token`, `tests/test_github_gate.py::test_github_errors_are_cant_check_never_enforced`, `tests/test_github_gate.py::test_a_commit_that_landed_without_a_go_is_broken` |
| GitLab, Jenkins and pre-push gates fail closed when EvalGo can't be reached | `tests/test_ci_templates.py::test_the_gitlab_job_and_the_jenkinsfile_carry_the_same_fail_closed_gate` |
| Deploys only by digest, only an image promoted from a GO that still holds | `tests/test_deploy_gate.py::test_a_tag_or_any_other_image_is_refused`, `tests/test_deploy_gate.py::test_a_go_that_stopped_holding_stops_the_deploy`, `tests/test_deploy_gate.py::test_a_tampered_attestation_or_release_is_refused`, `tests/test_deploy_gate.py::test_a_release_changed_after_promotion_is_refused` |
| Exceptions are narrow, time-limited, for waivable rules only, approved by someone other than the requester; integrity problems can't be waived | `tests/test_waivers.py::test_an_ineligible_waiver_is_refused`, `tests/test_waivers.py::test_an_integrity_problem_can_never_be_waived`, `tests/test_waivers.py::test_the_requester_cant_approve_and_another_person_can`, `tests/test_waivers.py::test_a_tampered_original_is_refused` |
| Keys rotate without voiding honest results; a revoked key or result never counts again | `tests/test_keyring.py::test_after_rotation_old_results_still_count_and_new_ones_need_the_new_key`, `tests/test_keyring.py::test_a_revoked_key_never_counts_again_whatever_date_it_signed`, `tests/test_keyring.py::test_a_revoked_result_stops_counting_and_the_gate_refuses_it` |
| Job requests from the app are untrusted input to the harness | `tests/test_jobs.py::test_the_check_refuses_anything_outside_the_format` |
| An exported audit pack is tamper-evident | `tests/test_evidence_exports.py::test_a_file_that_changed_after_the_pack_was_made_is_refused` |

**Open (decision 011, proposed):** the gate accepts any valid GO for the code, so an older GO still counts after a newer real-model run on exactly the same code, rules and golden set found a confirmed violation (seen on tiny-support, 16 Nov). Re-running until a GO would pass. The proposal: the newest full real-model result for those inputs decides.

**Open:** the approver's identity in an exception comes from the app (one local operator until login exists). The harness checks the names differ, but it can't check who clicked. Keys are files, not in an HSM or KMS, and there's no public transparency log (⛔ G8).

## 7. Cross-tenant leakage and unrestricted cross-team memory

One install is one team today; tenancy is a later row (⛔ X9). Nothing here claims otherwise.
