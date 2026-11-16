"""Production monitoring (journey step 7; Arch §5.5, §10; UX §9).

How a trace becomes a finding:

    deployment --OTLP/HTTP--> intake ------> spans, conversations      (intake.py)
                                 |  validate, redact, label simulated or live
    conversation idle for the policy's decision wait (tail decision)
        -> code checks on every eligible conversation                   (checks.py)
        -> sampling decision: random share, risk triggers, new versions (policy.py)
        -> LLM judges on the sample, run in the VM under the spend cap   (judging.py)
        -> outcomes -> findings and alerts                               (evalgo/findings.py)
    drift and cohorts against the baseline                              (drift.py)

A production result is never a release decision and never blocks anything that already
happened (Arch §10.1). Blocking a live action is the separate, optional guard (evalgo/guard).
"""
