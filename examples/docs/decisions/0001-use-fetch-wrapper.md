---
id: 1
title: "All HTTP calls go through web/src/api/client.ts"
status: accepted
date: 2026-03-02
paths: ["web/src/**/*.ts", "web/src/**/*.tsx"]
forbid: ["from 'axios'", "from \"axios\"", "re:\\bfetch\\(\\s*['\"]https?://"]
tags: [http, frontend]
---
## Context

Three different HTTP clients ended up in the frontend (axios, raw fetch, ky). Retries, auth refresh and error
reporting were implemented three times and behaved differently.

## Decision

Every request goes through `request()` in `web/src/api/client.ts`. It handles auth refresh, retries with backoff on
429/503, and reports failures. No direct `fetch("https://...")` calls and no axios.

## Alternatives considered

- Standardise on axios: bigger bundle, and we'd still need the auth wrapper.
- A shared fetch hook per component: doesn't cover non-React code.

## Consequences

New endpoints need a typed wrapper in `client.ts`. Tests mock `request()` instead of the network.
