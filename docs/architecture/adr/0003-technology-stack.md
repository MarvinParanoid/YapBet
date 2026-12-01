# ADR-0003: Technology stack

- Status: **Accepted (owner, 2026-12-01) — D17**: Python/FastAPI, PostgreSQL, React/TypeScript
- Date: 2026-12-01 (M0.3)
- Details: [system design §4](../system-design.md#4-technology-stack)

## Context

Need exact integers, reuse of the M0.2 settlement reference and tests, a mobile-first UI, minimal operations.

## Decision

PostgreSQL; Python 3.12+ with FastAPI, SQLAlchemy 2, Alembic and a PostgreSQL-backed job worker; React + TypeScript + Vite SPA/PWA; Caddy. Main alternative: TypeScript full stack (Next.js + Prisma) as in Yapped.

## Consequences

Direct reuse of the M0.2 code and its 55 tests; consistency with the YapScan proposal. No built-in admin (small server-rendered moderation pages needed). Two languages (Python, TypeScript).
