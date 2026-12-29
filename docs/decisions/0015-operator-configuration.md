# ADR 0015: A private minimal values file, bundle images, and a checked upgrade

## Context

An operator-local values file fell behind the configuration that had actually been applied (#222).
Upgrading with it would have been a valid Helm operation: `-f` replaces the previous user-supplied
values with chart defaults plus the file, so missing settings, resources and security objects are
removed without any error. Counting keys does not show this: `helm get values` can itself contain
many settings equal to chart defaults, and `helm get values --all` always does.

## Decision

Each upgrade takes its three inputs from three owners:

| Input | Source |
| --- | --- |
| Settings | One private values file holding only explicit overrides, kept and backed up outside this repository and outside the cluster |
| Images | `images.yaml` of the verified delivery bundle, applied last |
| Chart | The packaged chart of the same bundle, not a local checkout |

`scripts/helm_upgrade_check.py` renders these and compares the objects and hooks with the deployed
release before the upgrade. Only the pinned images may differ. Any other difference, including one
caused by a new chart default, stops the upgrade until the operator accepts that exact set of
differences by its fingerprint. The release is the comparison baseline, never the configuration
source. The upgrade then uses the same files with `--reset-values`.

A setting that must not move silently with a chart default (storage, retention, NetworkPolicy,
embedding identity) stays written in the file even when it equals the default.

Comparison is stricter than YAML: an unquoted scalar that could be read as anything but text is
compared as written, so a spelling change can be reported although the cluster would not notice.
Manifests that still allow two readings are refused with exit status 2: the `!` tag, a `<<` merge
key, a `!!binary` key, and keys of one mapping that may become the same JSON key. The chart uses none of these.
A bundle image is accepted only in the chart's own containers, each only for its own image. These
are recognised by kind, name suffix, container name, release namespace and release label, so an
extra object in that namespace that imitates all of them would be treated as the chart's own.

## Alternatives

- **The release's user-supplied values as the source.** Matches the cluster exactly, but the only
  copy is lost with the cluster, and a mistaken manual upgrade becomes the new truth. It remains
  the way to rebuild a lost private file.
- **`--reuse-values` / `--reset-then-reuse-values`.** Carries old settings forward implicitly and
  has the same single copy. With `--reuse-values` new chart defaults are not applied at all.
- **Computed values as the file.** Pins every default, so chart fixes never take effect.
- **Rendered diff by eye only.** Depends on the operator noticing; nothing fails on its own.
- **GitOps or a deployment service.** New infrastructure for one manually operated installation.

## Consequences

- The check is only as current as the baseline: it does not see changes made to live objects with
  `kubectl`, or objects applied outside the release (namespace, volumes, claims, Secrets,
  certificates managed elsewhere). Compare those with `kubectl diff`.
- Secret *contents* are not compared, only the references to them.
- A chart version does not identify chart content, because main deliveries reuse it. Use the
  bundle's commit.
- Losing both the cluster and the private file means writing the configuration again. Keep the
  [off-machine copy](../runbooks/minikube.md#upgrade-inputs) of the last successful upgrade.
- A renamed or added container that takes a bundle image must be added to the check; a test
  renders the chart to catch this.
