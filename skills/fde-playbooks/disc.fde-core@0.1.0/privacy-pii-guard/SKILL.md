---
name: privacy-pii-guard
description: Technical privacy audit checklist covering PII/secret leakage in logs and caches, quasi-identifier re-identification risk, write-path consent enforcement, and provable deletion.
target_roles: [discovery_ard, independent_reviewer]
source_origin: agency-agents/engineering/engineering-privacy-engineer.md
source_sha256: 0d00d2f0d3008a55000eb01f13adac54f40daf471d240a7c073477efe92376a6
effective_date: 2026-12-26
---

# Privacy & PII Technical Guard Checklist

1. **Shadow Store & Log Leakage**: Scan application logs, error traces, exception messages, analytics events, caches, exports, and raw receipt dumps for raw direct identifiers (name, email, phone, national ID, patient/account ID) and credentials/tokens.
2. **False Anonymization (Quasi-Identifiers)**: Never accept "name removed" as anonymized when quasi-identifier combinations (ZIP/region + birthdate + gender + visit date) remain unmasked or unaggregated and permit re-identification.
3. **Write-Path Consent & Purpose Enforcement**: Verify user consent/opt-out flags are actually enforced at write, export, and third-party transmission sites—not merely stored in a database column nobody reads.
4. **Data Minimization & Trust-Boundary Crossing**: Flag fields collected without documented purpose, undocumented third-party/cloud egress of L2/L3 or sensitive personal data, and missing pseudonymization before crossing boundaries.
5. **Complete Deletion & Retention Expiry**: Check that deletion/purge pipelines propagate across primary DBs, replicas, caches, search indexes, and exports with audit proof, and that retention clocks expire automatically rather than relying on manual cleanup.
6. **Hardened Pattern Hygiene**: Verify PII/path scrubbers handle embedded paths (not only line-start), Chinese-adjacent phone/ID patterns, JSON keys as well as values, and fail-closed rejection before persisting raw sensitive bytes.
7. **Evidence Discipline**: Cite exact file, line, leaked field/sink, and concrete data-flow path without echoing real personal data.
