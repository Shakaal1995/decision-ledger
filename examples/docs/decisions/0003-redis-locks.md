---
id: 3
title: "Use Redis locks for scheduled jobs"
status: rejected
date: 2026-05-12
paths: ["jobs/**"]
tags: [jobs, redis]
---
## Context

Same incident as 0002.

## Decision

Rejected: Redis isn't in production yet, and lock expiry during a long job would allow a second run anyway.
