# OKF to ThoughtSpot: is a generic converter feasible?

An assessment of converting Open Knowledge Format (OKF) bundles into Table and Model TML,
written 2026-12-21 against OKF v0.3.

## Summary

A generic converter is not feasible. OKF standardises the envelope of a document, not the
semantics a Model needs. Joins, metric formulas, grain and filters are outside the spec, so every
producer writes them its own way. A converter can serve only one producer's style at a time. Even
then, part of each bundle becomes text, and part is lost.

| Point | Finding |
|---|---|
| Spec | Only `type` is required. Concept types, body sections and link meanings are free. |
| Dialects | The two official example bundles already write joins two different ways. |
| Loss | Join variants, as-of joins, functions in joins, grain rules and policies do not become structure. |
| Drift | Translation can change numbers with no error. A producer's style and the two copies can drift too. |
| Converters here | None handles per-producer styles. Each takes a fixed vocabulary, or a safe subset plus flags. |

## 1. The spec leaves the semantics open

OKF v0.3 fixes frontmatter, trust, freshness, lifecycle and attested computations. The rest is
the producer's choice:

- A fixed taxonomy of concept types is a stated non-goal (§1). `type` is any string (§4.1).
- `# Schema` and `# Examples` are conventional headings, not requirements (§4.2).
- Links are untyped. The text around a link says what it means (§6.1).
- Typed relationships and semantic-layer templates are deferred to a later version (§12.2).
- The only structured SQL is an Attested Computation: one fixed query with parameters (§10).

## 2. Producers write the same thing differently

| | `acme_retail` (official example) | `crypto_bitcoin` (official example) |
|---|---|---|
| Joins | A sentence in a table's body | A `type: Reference` concept holding raw SQL |
| Metric formula | A pseudo-formula in an unlabelled code block | none |
| Extension keys | `x-acme-not` | none |

Bundles in the field go further. They add their own relationship types, YAML blocks inside the
body, several named join variants per table pair, and typed link lists. All of it is valid OKF.

## 3. What a Model can hold

| OKF content | ThoughtSpot | Verdict |
|---|---|---|
| Tables, columns, types, descriptions | Table TML | Maps, if the producer writes a parseable schema table. |
| Join keys, join type, cardinality | Model joins | Maps. Many-to-many is rejected; there is no referential-integrity field. |
| A literal in a join, i.e. `src_sys_id = 3` | Join `on` | Maps ([Model TML](../../agents/shared/schemas/thoughtspot-model-tml.md)). |
| A function in a join, i.e. `lower(name) = 'x'` | none | Lost, unless the warehouse adds a computed column. |
| Several named joins per table pair | One join per pair ([I14](../../agents/shared/schemas/ts-model-conversion-invariants.md)) | Approximated with one alias per variant. Nothing tells Spotter which to use. |
| As-of join, latest row at a date | none | Lost. A range join with an end column maps. |
| A parameter inside a join | not verified | Treat as lost (BL-740). |
| Metric pseudo-code or prose | Formula | Needs a person or an LLM, then review. |
| Attested Computation SQL | Formula | Only what the formula translator accepts. CTEs and subqueries are lost. |
| Grain, required group-by, policies | Spotter instructions | Text only. |
| `verified`, `stale_after`, `status` | none | No equivalent. Usable only to decide what to import. |

## 4. Drift

1. **Dialect drift.** OKF has no schema. A renamed key still gives a valid bundle, so an adapter
   that skips unknown shapes drops joins silently. It should fail on them.
2. **Translation drift.** The output imports and lints cleanly but returns different numbers.
   - I.e. moving a join's constant into a Model filter turns a left join into an inner join.
   - I.e. a `>=` standing in for an as-of join returned 88 against a true 32 in a live probe.
3. **Copy drift.** After conversion, the bundle and the Model change separately. OKF records
   `generated.at` and `stale_after`; a Model records neither.

## 5. What could be built instead

- **Generic core.** Read the envelope. Turn descriptions, keywords and policies into descriptions,
  synonyms and instructions. Skip `deprecated` concepts; flag `draft` ones.
- **One adapter per producer style.** Map it to one internal shape; fail on unknown shapes.
- **Reuse.** The existing TML generators and `ts formula translate`. Every item gets a loss status.
- **Proof.** Ask the same golden questions of the bundle and of the converted Model.

## Sources

- OKF v0.3 specification and example bundles: `open-knowledge-format/open-knowledge-format`.
- Join limits: [thoughtspot-model-tml.md](../../agents/shared/schemas/thoughtspot-model-tml.md) and
  [ts-model-conversion-invariants.md](../../agents/shared/schemas/ts-model-conversion-invariants.md).
- Loss reporting in the converters: each `ts-convert-from-*` skill's `references/coverage-matrix.md`.
