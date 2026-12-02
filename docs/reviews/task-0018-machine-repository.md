# TASK-0018 Machine repository transport source increment

Base: reviewed 6910dc1b8cf14fcb4e2c42ca982497e26250ab8c, application Draft PR144. Explicit operator
continuation authorizes source implementation, local synthetic tests and review. No physical Mac,
VM, engine, existing credential or model was accessed in this increment. No commit/push performed
by the implementation agent.

## Implemented

The host accepts an existing private password file, bounds it to 16–65536 bytes and transfers bytes
only on the explicit named-Machine SSH stdin channel. No credentials are generated, placed in argv
or stored in the host journal. The guest reuses its sealed source/allocation identity and unchanged
native Linux Podman guard, prepares a fresh private allocation-owned repository/password/seal, and
refuses partial or changed replay. It seals directory/password device/inode identities plus a
private password checksum. The public receipt binding excludes that checksum and password bytes.

Backup and upgrade use only fixed guest allocation paths through the unchanged native controller;
arbitrary repository/password paths and floating image arguments are refused. Native controller
quiescing, encryption, snapshot verification and acknowledged-write recovery behavior are preserved.
Recover uses the same sealed repository when available. Repository identity joins native generation
in completion receipts and reconciliation. Lost-ack repository preparation, backup or upgrade cannot
be blindly replayed; generic status cannot clear uncertainty. Incomplete intents still require
explicit operator inspection, rather than a speculative repair.

## Verification and limitations

Synthetic unit coverage includes selected stdin-only password transfer, password bounds, lost-ack
mutation fencing, exact prepared-path dispatch, mode/ownership seal, idempotent same-password replay,
changed-password refusal, directory/password/seal drift, pinned upgrade images and completed dispatch
reconciliation. Tests invoke no Docker/Podman/SSH processes and use no real password or model.
Independent review identified one pre-dispatch gap: `recover` originally checked repository drift
only after native invocation. It now checks every present repository component before dispatch,
including partial allocations and dangling seals. Refusal tests prove no controller invocation
for changed password/mode/directory/seal or missing/partial/linked repository state.

The focused orchestration/boundary/native-Podman/package/consistency suite passed 140 tests. Whole
repository Ruff lint/format (368 files), source secret scan with unchanged rules (zero findings)
and source diff whitespace checks passed. Independent review remains separate.

The helper image, Desktop paths, accepted Linux controller/guard, application src and charts are
unchanged in this increment. Existing host journal schema/old operations remain compatible. The new
repository is inside the same Machine: it is not an off-host backup or a fresh restore mechanism.
Physical SSH/password transport, actual native backup/upgrade/recovery and encrypted snapshot
semantics are NOT RUN by these mocks. Repository export, fresh-target restore, model transfer, full
Desktop service/TLS lifecycle, VM restart automation and full owned guest cleanup remain incomplete.

No additional model downloads, physical/corporate/paid access, token/credential/repository security
changes, registry publication, release/tag, merge, production data access or deployment occurred.

Next: parent obtains independent source review, freezes the exact corrective SHA and publishes
separate source evidence; actual personal Mac execution requires its own operator authorization.
