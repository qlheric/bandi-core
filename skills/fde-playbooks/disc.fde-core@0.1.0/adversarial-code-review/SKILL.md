---
name: adversarial-code-review
description: High-signal adversarial code review checklist focused on security flaws, concurrency/atomicity races, silent error swallowing, and contract breaks.
target_roles: [independent_reviewer]
source_origin: agency-agents/engineering/engineering-code-reviewer.md
source_sha256: 7509fcc3ea1dda46511b2801996305bf3d4a125576f9655ff0b63df25602f446
effective_date: 2026-12-26
---

# Adversarial Code Review Checklist

1. **Injection & Boundary Vulnerabilities**: Flag string-interpolated SQL, shell command concatenation, unsanitized HTML/XSS, path traversal (`..`, symlink escape), and unvalidated external input.
2. **Auth, SoD & Permission Enforcement**: Verify every write or privileged endpoint checks caller identity, tenant/resource scope, and separation-of-duties (preventing self-approval via case/whitespace/alias variants).
3. **Concurrency, Races & Non-Atomic Writes**: Flag check-then-act races without locks, direct in-place file overwrites without temp-file + atomic replace, partial multi-file updates without rollback, and non-idempotent retries.
4. **Silent Failure & Swallowed Exceptions**: Flag bare `except: pass`, swallowed errors returning fake success/empty defaults, and missing failure exit codes or error propagation on critical paths.
5. **Contract & Edge-Case Correctness**: Check boundary values (empty list, `0`, negative, `NaN`/`Infinity`, duplicate JSON keys, oversized payload) and verify public API/schema/hash backward compatibility.
6. **Test Integrity**: Flag tests that assert only happy paths, lack negative controls, mock away the component under test, or fail to exercise real error branches.
7. **Output Format**: Prioritize `blocker` vs `suggestion`. Every finding must include exact file path, line number, verbatim code quote, concrete exploit/failure scenario, and minimal fix direction.
