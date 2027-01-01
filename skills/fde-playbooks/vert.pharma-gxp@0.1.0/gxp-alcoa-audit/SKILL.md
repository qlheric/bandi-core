---
name: gxp-alcoa-audit
description: Regulated pharma GxP and ALCOA+ technical compliance checklist covering obsolete SOP blocking, audit-trail immutability, dual-signoff controls, and substance-over-checkbox evidence.
target_roles: [discovery_ard, independent_reviewer, ops_handover]
source_origin: agency-agents/security/security-compliance-auditor.md
source_sha256: ebb550ceef8011be23fe5a6fab0a7b3f77c2433f4d6aa22617a7eb87db97274f
effective_date: 2026-12-26
---

# Pharma GxP & ALCOA+ Technical Audit Checklist

1. **Obsolete SOP Zero-Tolerance**: Verify every cited SOP ID, version number, and effective/superseded status against the authoritative document register. Any citation or instruction relying on a superseded, expired, or draft SOP is a critical blocker.
2. **ALCOA+ Audit Trail Completeness**: Every creation, modification, or override of regulated batch records (BMR), lab results, or deviation/CAPA records must preserve immutable original value, new value, attributed operator ID (no shared accounts), synchronized timestamp, and mandatory change reason.
3. **Electronic Dual-Signoff & SoD (21 CFR Part 11 / GMP)**: Verify high-risk release, deviation closure, and batch disposition require independent second-person QA review (`reviewer != author`) with tamper-evident linkage between signature and record hash.
4. **Substance Over Checkbox Evidence**: Controls must prove continuous operation across the audit period via automated verifiable logs/hashes—not merely static policy PDFs or unverified self-attestations.
5. **Population, Sampling & Scope Boundaries**: Confirm audit boundary, excluded systems, and exception approvals (approver, rationale, expiry date, compensating control) are explicitly documented; flag undocumented carve-outs.
6. **Honest Non-Certification Boundary**: Technical evidence packs support QA/regulatory inspection and never substitute for formal regulatory certification or QA release authority (`regulatory_certification=false`).
7. **Evidence Discipline**: Quote exact SOP ID, record field, file path, and line number; mark legal interpretations outside technical control verification as requiring licensed QA/legal sign-off.
