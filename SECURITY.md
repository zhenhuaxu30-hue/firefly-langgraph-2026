# Security policy

## Supported scope

This repository is a local, deterministic portfolio prototype using synthetic manufacturing data.
`X-User-Id` is a demo identity selector, not authentication. The SQLite checkpoint, CSRF token and
work-order stores demonstrate state and side-effect boundaries; they are not a multi-process or
internet-facing deployment design.

## Safe local operation

- Bind Uvicorn only to `127.0.0.1` and do not expose the demo to the public internet.
- Keep `.env`, checkpoints, SQLite databases, logs and real alarm/SOP data outside Git.
- Use only the deterministic Offline workflow for the documented acceptance scenarios.
- Preserve the same actor and `thread_id` on resume; never bypass the CSRF and workspace checks.

## Reporting

Do not place credentials, private checkpoints, real user data or unredacted exploit payloads in a
public issue. Report a minimal synthetic reproduction privately to the repository owner and rotate
any possibly exposed credential before further investigation.
