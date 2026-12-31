# Audit of AnchorPrune v1.1.0

December 2026, against commit `d1c7ae3`. Every defect below was reproduced by running the v1.1.0 package, or confirmed in its source where marked *(source)*. The last column names the regression test that covers the fix.

Classes: **BUG** wrong behaviour, **NOT WIRED** present but without effect, **PARTIAL** works in part, **IMPLEMENTED**, **PLANNED**, **UNVERIFIED**, **NOT APPLICABLE**.

## High: rules or stored data could be lost or bypassed

| # | Class | What v1.1.0 did | Now | Test |
| --- | --- | --- | --- | --- |
| H1 | BUG | A harmless-looking sentence from a quarantined block became an anchor and reached the prompt | The whole block is screened first. Quarantine also withdraws anything derived from it | `test_no_sentence_of_a_quarantined_block_becomes_an_anchor`, `test_late_quarantine_withdraws_anchors_already_derived` |
| H2 | BUG | A two-line payload could print a fake `# System Anchors` section with a `[critical]` rule, and the mock model obeyed it | Untrusted text is indented or put on one line | `test_payload_cannot_forge_a_system_anchor_section` |
| H3 | BUG | A conflict with a system anchor was gated only if that anchor's priority was `critical` | Every system anchor is gated | `test_gate_covers_every_system_anchor_priority` |
| H4 | BUG | An override without one of the extractor's cue words was never checked | Every block is checked, whether or not anything is extracted | `test_conflict_without_an_extraction_cue_is_still_gated` |
| H5 | BUG | A system anchor could be replaced by reusing its id, or removed, and the step went ahead | Replacement is refused. A changed set of system anchors stops the step | `test_system_anchor_cannot_be_overwritten_by_id`, `test_tampered_system_anchor_stops_the_step` |
| H6 | BUG | Text written by a model-based compressor went into the prompt unchecked | It is screened, and the extractive version is used instead | `test_model_compressor_output_is_governed` |
| H7 | BUG | A caller-built block marked as already compressed skipped governance | Fields that governance owns are reset | `test_prebuilt_block_cannot_skip_governance` |
| H8 | BUG | A model extractor could claim that its own fact was cross-validated and cite any evidence | It is treated as a single model statement without evidence | `test_model_extractor_cannot_claim_validation_or_foreign_evidence` |
| H9 | BUG | Any retrieved text had the authority of a policy document | It is an unverified document, unless the caller attaches policy evidence | `test_retrieved_text_has_policy_authority_only_with_caller_supplied_policy_evidence` |
| H10 | BUG | The token budget was not enforced: 1258 tokens with a budget of 100 | Rules are mandatory, everything else is fitted, and overflow raises a typed error | `test_mandatory_overflow_raises_with_details`, `test_rendered_prompt_never_exceeds_the_budget` |
| H11 | BUG | Two simultaneous writes both returned 200 and one was lost | One succeeds, the other gets 409 | `test_concurrent_changes_never_lose_an_update` |
| H12 | BUG | A failed write left partial state, or a run that could not be opened | Each change is one transaction | `test_a_failed_write_changes_nothing`, `test_a_failed_create_leaves_no_run` |
| H13 | BUG | A model output that restated a rule was quarantined, and a report that a request was rejected could be classified as an override. In the holdout, 82% of overrides were missed | New clause-level detector. It is better, not solved: see [limits](claims.md#measured-detection-limits) | `test_holdout_score_matches_the_published_one` |

## Medium: wrong or missing behaviour with a smaller effect

| # | Class | What v1.1.0 did | Now | Test |
| --- | --- | --- | --- | --- |
| M1 | NOT WIRED | Conflict patterns of a policy pack chosen through config were ignored | Applied | `test_policy_pack_patterns_apply_when_selected_through_config` |
| M2 | NOT WIRED | `runtime.token_budget` in a config file had no effect | Applied when set | `test_config_budget_applies_only_when_set` |
| M3 | NOT WIRED | Profiles that require human review approved domain anchors on their own | They wait for `review_anchor` | `test_domain_anchor_waits_for_review_and_is_not_composed` |
| M4 | NOT WIRED | `Anchor.expires` was stored and never read | Enforced against an injectable clock | `test_expiry_follows_the_injected_clock` |
| M5 | NOT WIRED | `freshness_rules` of a pack were copied and never read *(source)* | They change the score | `test_pack_freshness_rules_change_scoring` |
| M6 | NOT WIRED | The configured semantic conflict detector was built and never called *(source)* | It adds a penalty, never a gate | `test_optional_semantic_detector_adds_a_penalty_but_never_a_gate` |
| M7 | BUG | One block produced a new copy of the same anchor on every step | Duplicates are recognised | `test_repeated_steps_do_not_accumulate_duplicates` |
| M8 | PARTIAL | Two opposite facts stayed active together | The newer or more authoritative one stays, and the other's text is withdrawn | `test_newer_fact_of_equal_authority_supersedes`, `test_opposite_reports_replace_each_other`, `test_newer_tool_report_replaces_an_opposite_one_without_evidence` |
| M9 | PARTIAL | Evidence could not be withdrawn *(source)* | Facts that rested only on it are withdrawn | `test_invalidated_evidence_withdraws_everything_resting_on_it` |
| M10 | BUG | `decision_impact: 5` was accepted, and the run could never be opened again | Refused with 422 | `test_out_of_range_impact_is_refused_and_the_run_stays_usable` |
| M11 | PARTIAL | A retried request was stored twice | Optional `Idempotency-Key` | `test_retry_with_the_same_key_returns_the_first_result` |
| M12 | BUG | Every write added a full snapshot: 33 for one step, 517 KB | One per step | `test_one_snapshot_is_kept_per_step` |
| M13 | BUG | Payload text was still in the database file after the run was deleted | Overwritten | `test_deleted_run_leaves_no_rows_and_no_text` |
| M14 | BUG | A failed migration left half its schema and could not be retried | Rolled back | `test_failed_migration_rolls_back_and_can_be_retried` |
| M15 | BUG | The estimator divided characters by four, so a 46-character Persian sentence counted as 11 tokens | Counts by script (41 for that sentence) | `test_unicode_is_not_undercounted` |

## Low

| # | Class | What v1.1.0 did | Now | Test |
| --- | --- | --- | --- | --- |
| L1 | BUG | Conflict records named the target as the word `system` | They name the anchor, and the one closest in wording when several conflict | `test_every_decision_has_a_reason_and_conflicts_name_real_ids`, `test_audit_names_the_rule_closest_to_the_conflict` |
| L2 | BUG | The Anthropic adapter always sent `temperature`, which current Claude models reject *(source and provider documentation; no live call)* | Sent only when set | `test_anthropic_request_omits_sampling_and_empty_system` |
| L3 | NOT WIRED | `llm.max_tokens` in config was ignored *(source)* | Passed to the adapter | `test_openai_uses_the_configured_output_limit` |
| L4 | BUG | The benchmark read AnchorPrune's milestones from its state and the baselines' from their prompts | All four are read from the prompt. No score changed | `tests/test_scenario_and_benchmark.py` |
| L5 | BUG | 8 type errors reported by mypy in `cli.py` | 0 in the package | Not in CI; run by hand |

## Confirmed as already working

- **IMPLEMENTED:** offline mock provider, byte-identical canonical benchmark, import boundaries (the core needs no FastAPI or provider SDK), audit trail, model proposals never become system anchors, wheel contents, API error shape, read-only dashboard.

## Not done, and why

- **NOT WIRED:** evidence cannot be attached or withdrawn over HTTP. The library supports it. Adding it needs a decision about who may vouch for evidence.
- **PLANNED:** a versioned API prefix, and authentication. Both were already listed as future work in v1.0.
- **UNVERIFIED:** calls to a real provider. The adapters are tested with fake clients.
- **NOT APPLICABLE:** multi-tenancy, billing, cloud deployment and distributed coordination. They are outside the project's scope.

## Changes to existing tests

One existing assertion changed. `tests/test_migrations.py` lists the migrations by name, and the new one, `add_state_version`, was added to that list. No test was skipped or weakened.

## Effect on published results

The canonical scenarios were not changed. Every governance rate stayed the same and AnchorPrune's prompts got smaller. [Old and new figures, including what got worse](history/benchmarks-v1.1.0/README.md).
