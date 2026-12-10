---
id: 2
title: "Scheduled jobs take a Postgres advisory lock"
status: accepted
date: 2026-05-19
paths: ["jobs/**"]
forbid: ["redis.lock(", "re:time\\.sleep\\(\\s*\\d{2,}"]
tags: [jobs, postgres, concurrency]
---
## Context

Two app servers both ran the nightly billing job after a deploy overlapped, and customers were charged twice.

## Decision

Every scheduled job runs inside `with advisory_lock(conn, JOB_ID):` and exits quietly if the lock is taken. We already
run Postgres, so this needs no extra infrastructure, and the lock is released automatically if the process dies.

## Consequences

Jobs need a stable numeric id. Long sleeps inside a job hold the lock, so don't add them.
