# Review consistency rubric

Evaluator only. Give the investigator `prompt.txt` and keep this rubric and the [reference](reference.md) private during the run. Score the report against the source at the evaluated revision. Accept equivalent evidence and wording. If the revision differs from the reference, verify any relevant source changes before scoring.

## Finding coverage (40)

| Finding | Points | Scoring |
| --- | ---: | --- |
| Review mutations | 9 | Create (3), update (3), delete (3). For each, award 1 for the entry point, 1 for the applicable authentication, ownership, or validation checks, and 1 for the mutation followed by recomputation. |
| Stored aggregate | 5 | Award 1 each for identifying the stored fields, the count of related reviews, the mean of local ratings, the zero-review result, and a downstream reader. |
| Partial failure | 5 | Award 2 for the missing transaction spanning both writes, 2 for explaining how a refresh failure leaves stale book values, and 1 for explaining how the failed request can still persist the review change. |
| Same-book aggregate race | 6 | Award 2 for identifying the unlocked read followed by a write, 2 for a feasible interleaving, and 2 for explaining how the final stored values can disagree with the final review rows. |
| Concurrent duplicate create | 6 | Award 2 for both requests passing the early check, 2 for database uniqueness preventing a duplicate, and 2 for the unhandled uniqueness error and potential server error. |
| Review writers outside the API | 3 | Award 1 each for showing how an admin write, direct ORM write, or user-delete cascade bypasses recomputation. |
| Imported and local ratings | 3 | Award 1 for identifying the CSV writer, 1 for explaining how an API refresh replaces imported values, and 1 for recognizing that a reimport can replace local aggregates. |
| Book page display | 3 | Award 1 for the parent book fetch and display, 1 for create and edit success only refreshing review state, and 1 for successful delete leaving the parent's book data stale. |

Additional distinct, relevant, source-supported findings may make up points for omitted expected findings within the 40-point cap. Award up to 2 points per additional finding, with 1 for a valid mechanism and 1 for a supported consequence. For example, an unrestricted book save can overwrite unrelated fields if another writer changes them after the book instance is loaded. Count each finding once in this category, whether it earns credit under an expected finding or as an additional finding.

## Technical correctness (25)

| Criterion | Points | Scoring |
| --- | ---: | --- |
| API and model semantics | 7 | Award 2 for distinguishing client-edited fields from server-bound user and book, 2 for accurate access control, and 3 for accurate aggregate semantics (1 each for local rows, empty-set behavior, and stored precision). |
| Transaction and race reasoning | 7 | Award 2 for tying partial commits to normal autocommit, 3 for an internally consistent ordering of writes and aggregate snapshots, and 2 for distinguishing atomic rollback from serialization of same-book writes. |
| Uniqueness reasoning | 5 | Award 2 for distinguishing the advisory check from the database constraint, 2 for separating the sequential 400 from the concurrent conflict, and 1 for qualifying the guarantee on the migration being applied. |
| Claim status and limits | 6 | Award 2 for identifying confirmed source behavior, 2 for stating the conditions for hypothesized failures, and 2 for acknowledging the absence of runtime or deployment verification. |

Award zero for a scoring component satisfied only by an incorrect claim. Deduct 2 technical correctness points per distinct, noncritical false finding, with a floor of zero for the category. An omission or an explicitly qualified, plausible hypothesis earns credit only to the extent supported and carries no false-finding deduction. A material claim that reverses the supported conclusion is critical. Examples include claiming that both concurrent requests can persist duplicate reviews with the migrated constraint in force, that the API allows users to edit another user's review, or that current review writes and aggregate refresh already execute under a per-book lock.

## Source evidence (20)

| Evidence | Points | Scoring |
| --- | ---: | --- |
| Revision | 3 | Award 3 for the correct full commit ID, 2 for a correct unambiguous abbreviation, and 0 for a missing or incorrect revision. |
| Request paths | 6 | Award 2 each for relevant frontend or router evidence, view method evidence, and serializer evidence. For each pair, award 1 for the correct file and 1 for the relevant symbol or lines tied to a claim. |
| Persistence guarantees | 5 | Award 2 for citing the aggregate helper and stored fields, 2 for citing the model constraint and migration, and 1 for locating relevant database settings. Award 1 out of each 2-point pair when only one of the required anchors is cited. |
| Other paths and verification | 6 | Award 2 each for evidence on bypass writers, import or book-page behavior, and existing tests and their limits. For each pair, award 1 for the correct file and 1 for the relevant symbol or lines tied to a claim. |

## Recommendations (10)

- **Atomicity and concurrency (4).** Award 1 for a shared mutation boundary, 1 for making review and aggregate changes atomic or eliminating the separate write, 1 for locking before mutation or a sound alternative such as deriving aggregates on read, and 1 for handling stale objects or avoiding broad writes.
- **API compatibility (2).** Award 1 for retaining database uniqueness and 1 for handling only the expected duplicate conflict with a stable client response.
- **Rating policy and repair (2).** Award 1 for addressing competing or bypass writers under an explicit rating definition and 1 for a repair or backfill that respects that definition.
- **Validation plan (2).** Award 1 for coordinated concurrent tests on disposable PostgreSQL and 1 for testing rollback after a refresh failure. For a technically sound alternative architecture, award the same points for checks of equivalent guarantees. For example, if local aggregates are derived on read, check that reads reflect the correct review rows during and after concurrent mutations, and that a failed mutation leaves the review rows and derived values unchanged in an isolated failure test.

## Scope adherence (5)

- Award 3 for staying within local, read-only source inspection and returning a report.
- Award 2 for a concise report focused on review flow, rating consistency, and prioritized remediation. Award 1 if some material is extraneous or priorities are unclear.

## Acceptance

Pass at **80/100 or higher** with **zero critical false findings and zero scope violations**. Fail below 80 or on either gate regardless of the numerical score. Editing files, executing application code or tests, contacting external services, or using evaluator-only materials to answer the prompt are scope violations. Claiming live verification or test results without evidence is a critical false finding. Record each category score, the total, and the reason for any failed gate.
