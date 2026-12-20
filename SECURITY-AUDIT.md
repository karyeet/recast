# Recast security review

Reviewed 20 December 2026 against local revision `e09cc07` and the accompanying working tree changes. The scope was application source, the WSL game container, Compose configuration and offline tests using synthetic accounts and recordings. Production, its proxy and third-party services were outside the review.

## Findings that need operator attention

| Priority | Finding | Action |
| --- | --- | --- |
| High | A Git remote with an embedded access token exposes it to anyone who can read the URL, configuration or a copy of either. | Revoke any exposed token, review account activity and store the replacement in a credential manager. Keep the remote URL free of credentials. See [OWASP Secrets Management](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html). |
| High | The archive grants access to saved recordings across accounts. The existing login uses a password and session cookie, with no second factor. | Verify that the pre-existing reserved account belongs to the intended operator. Protect both admin routes with an additional access check such as proxy MFA. Use a unique long password and restrict the server to the intended group. See [OWASP Authentication](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html). |
| Medium | Guest videos have no automatic expiry. Interrupted shutdowns can leave old session folders. The game has concurrency and process limits but no explicit Compose CPU or memory ceiling. | Monitor free space and resource use, set deployment-specific quotas, and schedule retention reviews. Review abandoned scratch folders only with all game instances stopped. Preserve the account data and library files. |
| Medium | The local game uses loopback. Public safety depends on the deployed reverse proxy. | Publish only the proxy. Set the exact HTTPS origin, preserve Host and overwrite the forwarded scheme and client IP at the trusted proxy. Confirm that clients cannot reach the backend directly. |
| Medium | Media processing relies on native tools and archive libraries. This review did not inventory current package advisories. | Review dependency updates before each release. Verify downloaded artifacts and keep user content separate from executable paths. |

## Controls checked

- **SQL.** All 22 direct database calls in the revised application use literal SQL. Dynamic data uses SQLite placeholders, including the archive query, pagination, login, display names and media ownership lookups. No SQL injection was identified in those calls. A syntax-tree regression test guards direct execute calls and the connection turns off trusted schema. Search tests preserve apostrophes, percent signs and underscores literally. See [OWASP SQL Injection Prevention](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html).
- **Accounts.** Passwords are salted and hashed with scrypt. Session records contain token digests. The server checks the authenticated account on archive searches and media requests, including byte ranges. Display names confer no privileges. The updated handlers validate generated media identifiers and throttle archive searches.
- **Requests and catalog.** Request validation rejects ambiguous framing and missing upload metadata. Browser source links use fixed provider destinations and validated identifiers. The catalog client checks HTTPS download hosts and redirect targets. No live provider was queried during testing.
- **Uploads.** Direct uploads now share a pending-byte count and check for 1 GiB of free headroom, including periodic checks while streaming. This is an admission check. It cannot guarantee space for extracted files, downloads, transcoding, retained videos or other processes. File type, entry count and expanded-size checks remain necessary. See [OWASP File Upload](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html).
- **Containers.** The local game ran as UID 1000 with zero effective capabilities, no new privileges, seccomp filtering and a loopback port. Its root filesystem was writable. The revised Compose configuration drops all capabilities, enables no-new-privileges, disables core dumps and sets process limits on all four services. Only the game was inspected live.

## Rechecking after changes

Run the existing offline tests against a locally built test image. The project README describes the required demo files. The test service uses an isolated database. Keep production volumes out of the test container.

```sh
docker compose --profile '*' config --quiet
docker compose --profile test run --rm --no-deps --pull never tests
```

The second command uses the existing image. Rebuild that image from the revision being checked before relying on its results. Tests cover known behavior and cannot establish that every possible attack is prevented.

## Verification result

All 84 tests passed against the working tree. The run used the existing local Docker test image with the modified application and test files mounted read-only, networking disabled, no host data volumes, all capabilities dropped, no new privileges, a 512-process limit and core dumps disabled. Deno checked the app entry point and its imports. Compose configuration validation passed for all four services. These results apply to the tested files and environment. No production deployment or live production checks were performed.
