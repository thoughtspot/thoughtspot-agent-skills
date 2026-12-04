#!/usr/bin/env bash
# scripts/pre-commit.sh
#
# Pre-commit validation hook. Runs the full validation suite before any commit.
# Install once with: bash scripts/install-hooks.sh  (a dispatcher in the shared hooks dir
# that runs the COMMITTING worktree's copy of this file; see BL-193)
#
# To skip in an emergency: git commit --no-verify (use sparingly)

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

# Only run if there are staged changes touching relevant files
STAGED=$(git diff --cached --name-only)
# Every trigger below greps a here-string (`grep -q PATTERN <<< "$STAGED"`), never
# `echo "$STAGED" | grep -q`: grep -q exits at its first match, echo then takes
# SIGPIPE once the list is over ~64 KiB, and pipefail turns the match into a false,
# so the check would be skipped without a word. Pinned by
# tools/validate/tests/test_precommit_triggers.py.

if [ -z "$STAGED" ]; then
  exit 0
fi

echo "Running pre-commit checks..."
echo ""

FAILED=0
# Skipped checks are counted separately so the final line never reads as an
# unqualified pass when a check checked nothing (see run_check).
SKIPPED=0
SKIPPED_LABELS=""

# ── Timing budget ────────────────────────────────────────────────────────────
# Every check's duration is printed inline and the suite total is checked
# against BUDGET_S at the end. When the budget is blown, the summary names the
# slow checks so they can be demoted to CI-only (validate.yml) instead of
# taxing every commit. perl Time::HiRes because macOS `date` lacks %N.
BUDGET_S=15
SLOW_CHECK_S=3
_now_ms() { perl -MTime::HiRes=time -e 'printf "%d", time()*1000'; }
SUITE_START_MS=$(_now_ms)
SLOW_CHECKS=""

_record_duration() {
  # $1 = label, $2 = start ms; prints "(N.Ns)" and tracks slow checks
  local dur_ms=$(( $(_now_ms) - $2 ))
  printf "(%d.%01ds)\n" $((dur_ms / 1000)) $(((dur_ms % 1000) / 100))
  if [ "$dur_ms" -ge $((SLOW_CHECK_S * 1000)) ]; then
    SLOW_CHECKS="${SLOW_CHECKS}    $1: $((dur_ms / 1000))s"$'\n'
  fi
}

# ── Python interpreter resolution ───────────────────────────────────────────
# Shared with scripts/pr-ready.sh. Sourced from the repo root this script cd'd to,
# not relative to $0: the hook runs via a dispatcher in the shared hooks dir.
# shellcheck source=lib/python-bin.sh
source "$REPO_ROOT/scripts/lib/python-bin.sh"

run_check() {
  local label="$1"
  local cmd="$2"
  local t0
  # Split the command into an argv ARRAY rather than relying on unquoted expansion.
  # Commands pass `--root .` (this script cd's to the repo root above), so no element
  # contains a space even when the repo path does.
  local -a args
  read -r -a args <<< "$cmd"
  printf "  %-30s " "$label"
  t0=$(_now_ms)
  if output=$("$PYTHON_BIN" "${args[@]}" 2>&1); then
    # Exit 0 with a line STARTING `SKIP` means the check could not run (e.g. a missing
    # tool): it checked nothing, so it must not read as PASS. Same convention as
    # run_checks.py's classify(); an indented per-item `  SKIP` line does not count.
    # Not added to FAILED — pre-commit reports it; run_checks.py decides whether a
    # skipped required check fails a PR.
    # Here-string, not `echo "$output" | grep -q`: grep -q exits at the first match,
    # echo then takes SIGPIPE on output over ~64 KiB, and pipefail turns the match
    # into a false — a SKIP read as PASS.
    if grep -qE '^SKIP' <<< "$output"; then
      printf "SKIP "
      _record_duration "$label" "$t0"
      grep -E '^(SKIP|NOTE )' <<< "$output" | sed 's/^/    /'
      SKIPPED=$((SKIPPED + 1))
      SKIPPED_LABELS="${SKIPPED_LABELS:+$SKIPPED_LABELS, }$label"
    else
      printf "PASS "
      _record_duration "$label" "$t0"
      # A passing check may still say what it did not check (a `NOTE  ...` line).
      echo "$output" | grep -E '^NOTE ' | sed 's/^/    /' || true
    fi
  else
    printf "FAIL "
    _record_duration "$label" "$t0"
    echo "$output" | sed 's/^/    /'
    FAILED=$((FAILED + 1))
  fi
}

# The closing line. A skip must stay visible here too, not only in its own row above.
_summary_line() {
  if [ "$SKIPPED" -gt 0 ]; then
    echo "All checks passed ($SKIPPED skipped: $SKIPPED_LABELS)."
  else
    echo "All checks passed."
  fi
}

# Always run these — they're fast and catch the most common mistakes
run_check "secrets"              "tools/validate/check_secrets.py --root ."
# Customer references — links into a tenant's internal systems (SharePoint/OneDrive,
# Atlassian, Slack, Google Docs/Drive, ThoughtSpot cluster hosts). The repo is public,
# and an example file can land anywhere, so this scans every staged text file rather
# than a path pattern. CI re-runs it over the whole tree with --all.
run_check "customer references"  "tools/validate/check_customer_references.py --root ."
# check_references.py runs unconditionally (not gated to a staged-file pattern) — it
# already fires on every commit, which is a superset of "fires when a SKILL.md,
# references/*.md, or docs/**/*.md changes" (audit finding 1.4 extended its scope to
# those file classes; the existing unconditional trigger already covers them).
run_check "reference paths"      "tools/validate/check_references.py --root ."
run_check "anti-patterns"        "tools/validate/check_patterns.py --root . --staged"
run_check "version sync"         "tools/validate/check_version_sync.py --root ."
# Repo hygiene — tracked-but-gitignored files + unexpected top-level tracked files
# (audit findings 1.1/1.2). Cheap (two `git ls-files` calls over the whole tree, not
# diff-based), so it runs unconditionally like secrets/references above rather than
# being gated to a staged-file pattern.
run_check "repo hygiene"         "tools/validate/check_repo_hygiene.py --root ."

# Backlog integrity — duplicate BL ids, dangling BL citations, conflict markers;
# warns, never fails, on OPEN items past or without an ISO-date target and on
# items closed in their section but open in the index: one `NOTE ` summary line
# shown on a pass, the lists when run by hand (BL-471).
# Runs unconditionally rather than gated to a staged-file pattern: rules 2 and 3
# are whole-tree queries (`git grep` / `git ls-files`), and the failure it exists
# to catch arrives via a MERGE, where the staged set is not a reliable signal.
run_check "backlog integrity"    "tools/validate/check_backlog_integrity.py --root ."

# The audit workflow can only run unattended if every tool it tells a finder to use is
# pre-approved (finding 18.1 — a 14-agent sweep stopped on one prompt per agent). Gated on
# either file, since the invariant couples the workflow to the allow-list.
if grep -qE '^(\.claude/(workflows/repo-audit\.js|settings\.json)|tools/validate/check_audit_workflow_permissions\.py)$' <<< "$STAGED"; then
  run_check "audit workflow perms" "tools/validate/check_audit_workflow_permissions.py --root ."
fi

# The aggregate CI gate must cover every pull-request job. Gated on the workflow being
# staged: the invariant can only be broken by editing that file, and it is the file the
# author is least likely to re-read (audit finding 7.1 — the gate that reported failures
# it could not act on).
# The checker's own path is in the trigger too: editing a gate must re-run it, or a broken
# gate lands green locally and only CI (which runs both unconditionally) catches it.
if grep -qE '^(\.github/workflows/validate\.yml|tools/validate/check_ci_gate_coverage\.py)$' <<< "$STAGED"; then
  run_check "CI gate coverage"   "tools/validate/check_ci_gate_coverage.py --root ."
fi

# Complexity ratchet on staged Python (soft-skips if radon isn't installed locally;
# enforced fully in CI). Blocks new/worsening god-functions; legacy is baselined.
if grep -q '\.py$' <<< "$STAGED"; then
  run_check "module health"      "tools/validate/check_module_health.py --root . --staged"
fi

# Duplicate module-level bindings on staged Python. Python keeps the LAST binding
# silently, and two branches adding the same name in different hunks merge clean —
# see the module docstring for the audit-check case this was built from.
if grep -q '\.py$' <<< "$STAGED"; then
  run_check "py redefinitions"   "tools/validate/check_python_redefinitions.py --root . --staged"
fi

# Line-count gate on staged ts_cli modules and report JS (BL-070, BL-503) — warn >500,
# fail >1000, plus a JS function-length gate. Complements the complexity ratchet:
# long-but-simple files slip past radon.
if grep -qE '^tools/ts-cli/ts_cli/.*\.(py|js)$' <<< "$STAGED"; then
  run_check "file size"          "tools/validate/check_file_size.py --root . --staged"
fi

# Only run YAML check if .md files are staged — checks staged files only, not full repo
if grep -q '\.md$' <<< "$STAGED"; then
  run_check "YAML blocks"        "tools/validate/check_yaml.py --root . --staged"
fi

# Snowflake SV YAML structural validator — runs when schema or worked-example .md files are staged
if grep -qE '(snowflake-schema|ts-to-snowflake|\.yaml$|\.yml$)' <<< "$STAGED"; then
  run_check "SV YAML structure"  "tools/validate/check_sv_yaml.py --root . --staged"
fi

# ThoughtSpot TML structural validator — fire on ANY staged .md file.
# check_tml self-filters: it only validates real Table/Model TML blocks and skips
# templates, partial snippets, worksheets, and non-TML YAML. Narrow filename triggers
# previously meant TML edits in other docs went unchecked.
if grep -qE '\.md$' <<< "$STAGED"; then
  run_check "TML structure"      "tools/validate/check_tml.py --root . --staged"
fi

# Open-items tracking — warn only (don't block commits on pre-existing UNTESTED items)
if grep -q 'open-items\.md' <<< "$STAGED"; then
  run_check "open items"         "tools/validate/check_open_items.py --root . --warn"
  run_check "open items index"   "tools/validate/generate_open_items_index.py --root . --check"
fi

if grep -q 'ts-object-model-agentql-query/' <<< "$STAGED"; then
  run_check "agentql offline bundle" "tools/validate/generate_agentql_offline.py --root . --check"
fi

# AgentQL Quest is built from lesson-sql.md and names lessons in learning-path.md; a recapture
# that moves the SQL, or a course renumbering, must not silently break the game.
if grep -qE '^tools/quest/|ts-object-model-agentql-query/references/(lesson-sql|learning-path)\.md$' <<< "$STAGED"; then
  run_check "agentql quest"          "tools/validate/check_agentql_quest.py --root ."
fi

# Cross-file consistency — runs when agents/, README.md, or SETUP.md are touched
# Ensures README skills table, SETUP.md symlink steps and the agents/shared/CLAUDE.md
# directory map stay in sync with repo structure
if grep -qE '(^agents/|README\.md|SETUP\.md)' <<< "$STAGED"; then
  run_check "consistency"        "tools/validate/check_consistency.py --root . --staged"
fi

# README skills tables — generated from each SKILL.md's `metadata:` block (category,
# summary, and the Setup / Conversion columns) by generate_readme_skills.py. The tables
# were hand-kept and their counts drifted (the README once said 32 skills while its
# tables held 36). --check fails on drift or invalid metadata, naming the file. Runs
# when a SKILL.md, a coverage matrix it links, README.md, the generator or the _dirs /
# _git helpers it discovers skills with changes.
if grep -qE '(^agents/(cli|claude)/[^/]+/(SKILL|references/coverage-matrix)\.md$|^README\.md$|^tools/validate/(generate_readme_skills|_dirs|_git)\.py$)' <<< "$STAGED"; then
  run_check "readme skills tables" "tools/validate/generate_readme_skills.py --root . --check"
fi

# Skill versioning — runs when any SKILL.md is touched
# Step 1: interactively suggest a changelog entry if one is missing (TTY only)
# Step 2: validate that every staged skill has a changelog entry
if grep -q 'SKILL\.md' <<< "$STAGED"; then
  "$PYTHON_BIN" tools/validate/suggest_skill_version.py --root "$REPO_ROOT"
  run_check "skill versions"     "tools/validate/check_skill_versions.py --root ."
fi

# Skill context cost — a SKILL.md is loaded into context on every invocation;
# gate its estimated-token size (warn >12k, fail >25k — BL-128 extraction is
# the remedy). Runs when a SKILL.md or the validator itself is touched.
if grep -qE '(agents/(cli|claude)/.*/SKILL\.md|tools/validate/check_skill_context_cost\.py)' <<< "$STAGED"; then
  run_check "skill context cost" "tools/validate/check_skill_context_cost.py --root . --staged"
fi

# Smoke tests — every Claude skill (not on the allowlist) must have a smoke test,
# and non-credential ALLOWLIST exemptions must cite an OPEN, dated smoke-test BL-NNN for
# the skill (audit 6.3, BL-451). Runs when a SKILL.md, a smoke test, the validator
# itself, check_backlog_integrity.py (whose reading of the backlog it reuses), or
# docs/backlog.md (closing a cited item breaks its exemption) is touched.
if grep -qE '(agents/(cli|claude)/.*/SKILL\.md|tools/smoke-tests/|tools/validate/check_smoke_tests\.py|tools/validate/check_backlog_integrity\.py|docs/backlog\.md)' <<< "$STAGED"; then
  run_check "smoke tests"        "tools/validate/check_smoke_tests.py --root . --staged"
fi

# Skill naming — every skill across all runtimes (cli / claude) must
# match a documented family pattern (see .claude/rules/skill-naming.md).
# Runs when a SKILL.md, the rule itself, or the validator is added/renamed.
if grep -qE '(agents/(cli|claude)/.*/SKILL\.md|\.claude/rules/skill-naming\.md|tools/validate/check_skill_naming\.py)' <<< "$STAGED"; then
  run_check "skill naming"       "tools/validate/check_skill_naming.py --root ."
fi

# Coverage matrix — every ts-convert-* skill must have references/coverage-matrix.md
# Runs when a converter skill is touched or the validator itself changes
if grep -qE '(agents/cli/ts-convert-|tools/validate/check_coverage_matrix\.py)' <<< "$STAGED"; then
  run_check "coverage matrix"     "tools/validate/check_coverage_matrix.py --root ."
fi

# Harness routing (18.4) — no Haiku pin on a delegated agent, and any `model:` pin
# carries a `# reason:` comment in its frontmatter (the table-sync assertions were
# dropped 2026-08-28 with the assignments table itself). Runs when any agent
# definition, the routing rule, or the validator itself is touched. Nothing read
# harness config at all before this; that is how a stale `model: haiku` pin sat in
# the tree contradicting the rule until a manual sweep found it.
if grep -qE '(\.claude/agents/|\.claude/rules/model-routing\.md|tools/validate/check_harness_routing\.py)' <<< "$STAGED"; then
  run_check "harness routing"      "tools/validate/check_harness_routing.py --root ."
fi

# Converter parity (BL-217) — a converter must not emit a ThoughtSpot function that
# does not exist, must adopt the shared formula helpers, and (requirement C, BL-447) must
# not map a source aggregation to the literal COUNT_DISTINCT. Runs when any converter
# package, any converter skill, or the validator itself is touched. Scope is
# discovered from agents/cli/ts-convert-*, so a NEW converter is covered with no edit.
if grep -qE '(agents/cli/ts-convert-|tools/ts-cli/ts_cli/|tools/validate/check_converter_parity\.py)' <<< "$STAGED"; then
  run_check "converter parity"    "tools/validate/check_converter_parity.py --root ."
fi

# Formula catalog cross-check — mapping files must only reference valid TS functions
# from thoughtspot-formula-patterns.md. Runs when any mapping or the catalog is touched.
if grep -qE 'agents/shared/(mappings/|schemas/thoughtspot-formula-patterns\.md)' <<< "$STAGED"; then
  run_check "formula catalog"     "tools/validate/check_formula_catalog.py --root ."
fi

# Mapping/code sync — the mapping doc and its Python translator are two hand-kept
# copies of one ruleset, and until this gate nothing compared them: check_formula_catalog
# reads only *.md. sv_sql.py emitted the six BL-171 functions for three CLI versions
# AFTER the doc rows were corrected.
#
# Triggered by the UNION of both sides' patterns, because either side can drift alone:
# the translator Python, the mapping docs, the catalog itself, a converter skill (scope
# is discovered from agents/cli/ts-convert-*), or this validator.
if grep -qE '(tools/ts-cli/ts_cli/|agents/shared/(mappings/|schemas/thoughtspot-formula-patterns\.md)|agents/cli/ts-convert-|docs/function-maps/ts-(excel|sheets)-function-mapping\.md|tools/validate/check_mapping_code_sync\.py)' <<< "$STAGED"; then
  run_check "mapping/code sync"   "tools/validate/check_mapping_code_sync.py --root ."
fi

# No v1 endpoints — the repo is v1-free (.claude/rules/ts-cli.md). Guard against a
# new /tspublic/v1/ call slipping into the CLI. Runs when any Python source under
# tools/ or agents/ is staged, or the validator itself changes.
if grep -qE '(^(tools|agents|scripts)/.*\.py$|tools/validate/check_no_v1_endpoints\.py)' <<< "$STAGED"; then
  run_check "no v1 endpoints"     "tools/validate/check_no_v1_endpoints.py --root ."
fi

# Internal imports — every `from ts_cli.X import Y` in tools/ts-cli/ts_cli/ must
# resolve statically: Y must be defined, re-exported, or a real submodule of X (audit
# finding 4.2 / 17.1 — a function-local broken import that ImportErrors on first real
# use, invisible to import-time checks and every existing test). Runs when ts_cli
# Python source or the validator itself changes.
if grep -qE '(^tools/ts-cli/ts_cli/.*\.py$|tools/validate/check_internal_imports\.py)' <<< "$STAGED"; then
  run_check "internal imports"   "tools/validate/check_internal_imports.py --root ."
fi

# Audit rule catalog — `ts audit`'s rules are YAML data, and a mistyped scope, operator
# or category id fails silently (the rule just never fires). Validates the whole
# catalog (unknown keys/vocabulary, duplicate ids, profile overrides, band order,
# missing examples, a stale generated check-catalog.md or SKILL.md block) when anything
# under ts_cli/audit/, the validator or either generated doc changes. Rule ids are held to their history against the
# merge base with the LOCAL origin/main (offline; an id only this branch added may still
# be dropped) — skipped with a notice when there is no local origin/main; CI checks
# against origin/main.
if grep -qE '(^tools/ts-cli/ts_cli/audit/|tools/validate/check_audit_catalog\.py|^agents/cli/ts-audit/references/check-catalog\.md|^agents/cli/ts-audit/SKILL\.md)' <<< "$STAGED"; then
  run_check "audit catalog"      "tools/validate/check_audit_catalog.py --root . --merge-base-with origin/main"
fi

# No inline TML-invariant gate — CLI convert skills must gate imports with `ts tml lint`,
# not a hand-rolled grep gate (.claude/rules/ts-cli.md; audit angle 11). Runs when a
# convert skill or the validator changes.
if grep -qE '\.(md|py)$' <<< "$STAGED"; then
  run_check "lint invariant list" "tools/validate/check_lint_invariant_list.py --root ."
fi

if grep -qE '(^agents/cli/ts-convert-.*/SKILL\.md|tools/validate/check_no_inline_tml_gate\.py)' <<< "$STAGED"; then
  run_check "no inline tml gate" "tools/validate/check_no_inline_tml_gate.py --root ."
fi

# I7 untranslatable gate — every conversion skill must tell the model to open its
# formula-translation reference before calling an expression untranslatable. Runs when
# any convert skill or the validator changes.
if grep -qE '(^agents/cli/ts-convert-.*/SKILL\.md|tools/validate/check_i7_gate\.py)' <<< "$STAGED"; then
  run_check "i7 gate"            "tools/validate/check_i7_gate.py --root ."
fi

# Open-item citations must resolve. `check_open_items` grades the items; nothing
# resolved a REFERENCE to one, so a citation could name an item that never existed
# and stay silent (audit 5.3: five such citations in ts-dependency-manager alone).
if grep -qE '(^agents/.*\.(md|py)$|tools/validate/check_open_item_citations\.py)' <<< "$STAGED"; then
  run_check "open-item citations" "tools/validate/check_open_item_citations.py --root ."
fi

# No inline Python TML assembly — CLI convert skills must use `ts tableau build-model`,
# not hand-rolled Python heredocs for formula import. Runs when a convert skill or the
# validator changes.
if grep -qE '(^agents/cli/ts-convert-.*/SKILL\.md|tools/validate/check_skill_cli_usage\.py)' <<< "$STAGED"; then
  run_check "no inline tml assembly" "tools/validate/check_skill_cli_usage.py --root ."
fi

# No inline requests/urllib — Claude skills use the `ts` CLI, never direct
# requests/urllib calls to a ThoughtSpot endpoint (.claude/rules/ts-cli.md; audit
# finding 5.2). Runs when a CLI/Claude SKILL.md or the validator changes.
if grep -qE '(^agents/(cli|claude)/.*\.(md|py)$|tools/validate/check_no_inline_requests\.py)' <<< "$STAGED"; then
  run_check "no inline requests" "tools/validate/check_no_inline_requests.py --root ."
fi

# Pagination convention — ts-cli.md promises auto-pagination on every search-style
# command; guard against a new hard-capped record_size literal slipping back in
# (audit finding 14.2). Runs when ts_cli Python source or the validator changes.
if grep -qE '(^tools/ts-cli/ts_cli/.*\.py$|tools/validate/check_pagination_convention\.py)' <<< "$STAGED"; then
  run_check "pagination convention" "tools/validate/check_pagination_convention.py --root ."
fi

# Slash-command references — every /ts-<skill> mention in agents/ docs must resolve
# to a real skill directory, or be an explicitly justified planned-skill allowlist
# entry (audit finding 1.1). Runs when any doc under agents/ or the validator changes.
if grep -qE '(^agents/.*\.md$|tools/validate/check_slash_command_refs\.py)' <<< "$STAGED"; then
  run_check "slash-command refs" "tools/validate/check_slash_command_refs.py --root ."
fi

# Orphan reference files — every agents/{cli,claude}/**/references/*.md
# must be cited somewhere else in the repo (or allowlisted by basename, e.g.
# open-items.md) — audit finding 1.1 (the two update-mode-spec.md Mode C design docs
# that lingered "pending implementation" long after Mode C shipped). Runs when any
# references/*.md file or the validator itself changes.
if grep -qE '(^agents/.*references/.*\.md$|tools/validate/check_orphan_references\.py)' <<< "$STAGED"; then
  run_check "orphan refs" "tools/validate/check_orphan_references.py --root ."
fi

# SKILL.md flag cross-check — every `ts <group> <command> --<flag>` a SKILL.md
# instructs must be a real registered option (audit finding 11.1b). Runs when a
# SKILL.md, a ts_cli command module, or the validator changes — a flag rename in
# ts_cli with no matching doc update is exactly the bug class this closes.
if grep -qE '(^agents/(cli|claude)/.*/SKILL\.md|^tools/ts-cli/ts_cli/commands/.*\.py$|tools/validate/check_skill_flag_usage\.py)' <<< "$STAGED"; then
  run_check "flag cross-check" "tools/validate/check_skill_flag_usage.py --root ."
fi

# Currency anchors — SOFT nudge here (prints missing + stale anchors, never blocks the
# commit) when a shared mapping OR schema file is edited. Presence is hard-gated in CI
# (--check) so an anchorless new file fails the PR; staleness stays soft everywhere.
# (.claude/rules/repo-audit.md, angle 13.)
if grep -qE '^agents/shared/(mappings|schemas)/.*\.md$|^agents/cli/ts-object-model-agentql-query/references/limitations\.md$' <<< "$STAGED"; then
  "$PYTHON_BIN" tools/validate/check_mapping_currency.py --root "$REPO_ROOT" --staged || true
fi

# ts-dependency-manager: soft nudge if SKILL.md or open-items.md is staged without
# also staging references/dependency-types.md. Never blocks. (TTY only)
if grep -qE '^agents/cli/ts-dependency-manager/(SKILL\.md|references/open-items\.md)$' <<< "$STAGED"; then
  "$PYTHON_BIN" tools/validate/suggest_dependency_types.py --root "$REPO_ROOT"
fi

# Repo changelog — for significant staged changes (new skills, ts-cli bumps, new shared
# files, MAJOR/MINOR skill version bumps):
#   1. interactively suggest + auto-insert an entry (TTY only)
#   2. GATE — fail the commit if no same-day CHANGELOG.md entry exists. Runs in non-TTY too
#      (CI / agent-driven commits), so the entry can't be silently skipped.
"$PYTHON_BIN" tools/validate/suggest_repo_changelog.py --root "$REPO_ROOT"
run_check "repo changelog"     "tools/validate/suggest_repo_changelog.py --root . --check"

# Audit freshness — SOFT nudge (never blocks, silent unless due) when an external
# sweep or a full audit is due by time or by accumulated work (.claude/rules/repo-audit.md).
"$PYTHON_BIN" tools/validate/check_audit_freshness.py --root "$REPO_ROOT" || true

# Quality gates catalog — re-generated from pre-commit.sh + validate.yml +
# validator docstrings. Staleness check when any source of truth changes.
if grep -qE '(^scripts/pre-commit\.sh$|^\.github/workflows/validate\.yml$|^tools/validate/.*\.py$|^docs/quality-gates\.md$)' <<< "$STAGED"; then
  run_check "quality gates catalog" "tools/validate/generate_quality_gates.py --root . --check"
fi

# Only run unit tests if Python source files are staged.
#
# Two separate pytest invocations, not one combined command: ts-object-model-erd/tests
# is its own bare "tests" package (tests/__init__.py with no distinguishing parent
# package) — same as tools/ts-cli/tests. pytest's conftest module registration collides
# (ImportPathMismatchError / "Plugin already registered under a different name") if two
# same-named "tests" packages are collected in a single invocation. tools/validate/tests
# has no __init__.py, so it can safely share an invocation with tools/ts-cli/tests.
#
# Exit code is checked directly — NOT grepped from the summary line. A failing run's
# "3 failed, 898 passed" text still contains the word "passed", which previously made
# this gate false-PASS on real failures.
#
# PYTHONPATH is pinned to this checkout's own tools/ts-cli so tests import THIS repo's
# ts_cli, not a stale editable-install copy pointing at a different checkout — matters
# when running from a git worktree, where `pip install -e` typically points back at the
# original clone.
export PYTHONPATH="$REPO_ROOT/tools/ts-cli${PYTHONPATH:+:$PYTHONPATH}"

run_pytest() {
  local label="$1"
  shift
  local t0
  printf "  %-30s " "$label"
  t0=$(_now_ms)
  # The chosen interpreter's directory first on PATH, as an absolute path (a relative
  # CHECKS_PYTHON would otherwise resolve against each child's working directory). For a
  # virtual environment, whose bin holds a `python3` that is the same interpreter, a test
  # that starts a shell calling a bare `python3` then gets its packages. An interpreter
  # the search chose outside a venv may sit beside a different `python3` (BL-652).
  local py_dir
  py_dir="$(cd "$(dirname "$(command -v "$PYTHON_BIN")")" && pwd)"
  if output=$(PATH="$py_dir:$PATH" "$PYTHON_BIN" -m pytest "$@" -q --tb=short 2>&1); then
    printf "PASS "
    _record_duration "$label" "$t0"
  else
    printf "FAIL "
    _record_duration "$label" "$t0"
    echo "$output" | sed 's/^/    /'
    FAILED=$((FAILED + 1))
  fi
}

# A merge OF MAIN stages every .py file main changed, code CI has already tested on
# main. On such a merge, run the suites only for a .py file whose staged content is
# neither side's tip unchanged: it differs from HEAD (it is staged) AND from MERGE_HEAD,
# so it is a conflict resolution or a combination of both sides. Each side was tested
# on its own; the merged tree is tested by CI. A merge of any other branch runs the
# suites as usual. (Extracted between these markers by test_precommit_merge_skip.py.)
# BEGIN py-needing-tests
py_needing_tests() {  # $1 = the staged file list; prints the .py files to test for
  local py main_ref
  py="$(grep '\.py$' <<< "$1")" || py=""
  if [ -z "$py" ] || ! git rev-parse -q --verify MERGE_HEAD >/dev/null; then
    printf '%s' "$py"; return
  fi
  # Main is found by the canonical repo's URL, never by remote name: in a fork clone
  # `origin/main` is the fork's copy, which CI may never have tested.
  local remote url
  main_ref=""
  for remote in $(git remote); do
    url="$(git remote get-url "$remote" 2>/dev/null)" || continue
    if grep -Eiq '^(https://([^@/]+@)?github\.com/|ssh://git@github\.com(:22)?/|git@github\.com:)thoughtspot/thoughtspot-agent-skills(\.git)?/?$' <<< "$url" \
       && git rev-parse -q --verify "refs/remotes/$remote/main" >/dev/null; then
      main_ref="refs/remotes/$remote/main"; break
    fi
  done
  if [ -z "$main_ref" ] || ! git merge-base --is-ancestor MERGE_HEAD "$main_ref"; then
    printf '%s' "$py"; return
  fi
  comm -12 <(sort <<< "$py") <(git diff --cached --name-only MERGE_HEAD -- '*.py' | sort)
}
# END py-needing-tests

PY_STAGED="$(py_needing_tests "$STAGED")"
PY_ANY="$(grep '\.py$' <<< "$STAGED")" || PY_ANY=""
if [ -z "$PY_STAGED" ] && [ -n "$PY_ANY" ]; then
  echo "  unit tests                     SKIP (a merge of main: each staged .py file is main's, tested on main; CI tests the merged tree)"
  SKIPPED=$((SKIPPED + 1))
  SKIPPED_LABELS="${SKIPPED_LABELS:+$SKIPPED_LABELS, }unit tests (merge of main)"
fi

if [ -n "$PY_STAGED" ]; then
  run_pytest "unit tests (ts-cli)"      tools/ts-cli/tests/ tools/validate/tests/ tools/formula-fidelity/tests/ tools/agentql-retest/tests/ tools/quest/tests/ tools/pr-metrics/tests/
  run_pytest "unit tests (erd)"         agents/cli/ts-object-model-erd/tests/
fi

echo ""

# ── Timing summary ───────────────────────────────────────────────────────────
SUITE_MS=$(( $(_now_ms) - SUITE_START_MS ))
if [ "$SUITE_MS" -gt $((BUDGET_S * 1000)) ]; then
  echo "  WARN: pre-commit took $((SUITE_MS / 1000))s — over the ${BUDGET_S}s budget."
  if [ -n "$SLOW_CHECKS" ]; then
    echo "  Slowest checks (>${SLOW_CHECK_S}s):"
    printf "%s" "$SLOW_CHECKS"
  fi
  echo "  Consider demoting the slowest to CI-only (.github/workflows/validate.yml)"
  echo "  or tightening their staged-file trigger — see docs/quality-gates.md."
  echo ""
fi

if [ "$FAILED" -gt 0 ]; then
  echo "$FAILED check(s) failed. Fix the issues above, then re-stage and commit."
  echo "To skip (emergency only): git commit --no-verify"
  exit 1
fi

# ── Main branch skill audit ───────────────────────────────────────────────────
# On any commit to main that touches a skill in ANY runtime, show the full skill
# inventory and require explicit confirmation that every skill belongs in this repo.
# This prevents accidentally committing skills that live in other projects.
# (The agents/claude -> agents/cli rename meant this only watched agents/claude/ —
#  CLI skill additions slipped through unaudited. Now spans all runtimes.)
CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")

if [ "$CURRENT_BRANCH" = "main" ] && grep -qE '^agents/(cli|claude)/' <<< "$STAGED"; then
  # What skill-level changes are in this commit? Names keep the runtime prefix
  # (e.g. cli/ts-dependency-manager) so the same skill name across runtimes is unambiguous.
  ADDING=$(git diff --cached --name-only --diff-filter=A \
    | grep -E '^agents/(cli|claude)/[^/]+/SKILL\.md$' \
    | sed 's|agents/||;s|/SKILL\.md||' | sort)
  REMOVING=$(git diff --cached --name-only --diff-filter=D \
    | grep -E '^agents/(cli|claude)/[^/]+/SKILL\.md$' \
    | sed 's|agents/||;s|/SKILL\.md||' | sort)
  UPDATING=$(git diff --cached --name-only \
    | grep -E '^agents/(cli|claude)/[^/]+/' \
    | sed -E 's|^agents/([^/]+)/([^/]+)/.*|\1/\2|' | sort -u \
    | grep -vxF "$ADDING" | grep -vxF "$REMOVING")

  # Skills on disk after staging (find reflects the post-staged filesystem state)
  ALL_SKILLS=$(find agents/cli agents/claude \
      -maxdepth 2 -name 'SKILL.md' 2>/dev/null \
    | sed 's|^agents/||;s|/SKILL\.md$||' | sort)

  echo "  ── Main branch skill audit ──────────────────────────────────────"
  echo ""

  if [ -n "$ADDING" ]; then
    while IFS= read -r s; do echo "  + Adding:   $s"; done <<< "$ADDING"
  fi
  if [ -n "$REMOVING" ]; then
    while IFS= read -r s; do echo "  - Removing: $s"; done <<< "$REMOVING"
  fi
  if [ -n "$UPDATING" ]; then
    while IFS= read -r s; do echo "  ~ Updating: $s"; done <<< "$UPDATING"
  fi

  echo ""
  echo "  Skills in this repo after commit:"
  if [ -n "$ALL_SKILLS" ]; then
    while IFS= read -r s; do echo "    $s"; done <<< "$ALL_SKILLS"
  else
    echo "    (none)"
  fi
  echo ""
  printf "  All of the above belong in thoughtspot-agent-skills? [y/N] "

  if [ -e /dev/tty ]; then
    read -r confirm < /dev/tty
  else
    echo ""
    echo "  Non-interactive terminal — cannot prompt. Aborting commit to main."
    echo "  Use --no-verify only if you are certain this is correct."
    exit 1
  fi

  case "$confirm" in
    y|Y) ;;
    *)
      echo ""
      echo "  Commit to main cancelled."
      echo "  Remove any skills that don't belong, then re-stage and commit."
      exit 1
      ;;
  esac
  echo ""
fi

_summary_line
