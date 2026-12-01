# Changelog

All notable changes to this project are documented here. Versions follow [Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-01

First public release.

- MIT license, packaging metadata, and GitHub Actions CI: Python 3.9-3.13 on Linux, shell tests under a source-built GNU Bash 3.2.57, and a separate macOS workflow.
- README rewritten for general use: quick start, pip install from GitHub, `install.sh` for shared clones, vendored-copy recipe.
- README: "Setting your API key" covers a plain environment variable or [cred-broker](https://github.com/kcherry497/cred-broker) for AI coding agents.
- Contributing guide, security policy, issue and pull-request templates, Dependabot for Actions.
- Test fixtures anonymized (documentation IP ranges, placeholder pod ID).
- No change to client, CLI, or Bash library behavior.

## [0.1.1] - 2026-11-29

- `create` snapshots the IDs of same-name pods before its first POST. The retry guard and recovery only return a pod that is not in that snapshot, so an older same-name pod is never mistaken for the newly created, billing one.
- `find_pod` gains `exclude_ids`.

## [0.1.0] - 2026-11-29

- Initial release: `RunPod` client for REST v2 (list, get, find, start, stop, restart, terminate, network volumes, create with guarded GPU fallback, `wait_status`, `wait_ssh` with a TCP check), pure helpers (`pod_state`, `ssh_endpoint`, `to_v1`), the `runpodkit` CLI, the Bash library, and `install.sh`.
