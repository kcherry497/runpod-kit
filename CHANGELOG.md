# Changelog

All notable changes to this project are documented here. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-12-01

- `RunPod.gpu_types(secure_cloud=True)` and `runpodkit gpus [--community] [--min-vram GB]`: GPU types with VRAM, price per GPU-hour and stock, cheapest first (RunPod's GraphQL API; REST v2 has no GPU listing). `RUNPOD_GRAPHQL_URL` overrides the endpoint.

- Published on PyPI: `pipx install runpodkit` / `pip install runpodkit` (released automatically from GitHub releases via Trusted Publishing).

## [0.2.0] - 2026-12-01

First public release.

- MIT license, packaging metadata, and GitHub Actions CI: Python 3.9-3.15 on Linux, shell tests under a source-built GNU Bash 3.2.57, and a separate macOS workflow.
- README rewritten for general use: quick start, pip install from GitHub, `install.sh` for shared clones, vendored-copy recipe.
- README: "Setting your API key" covers a plain environment variable or [cred-broker](https://github.com/kcherry497/cred-broker) for AI coding agents.
- Contributing guide, security policy, issue and pull-request templates, Dependabot for Actions.
- Test fixtures anonymized (documentation IP ranges, placeholder pod ID).
- `create`: if the recovery lookup after an uncertain POST also fails, the error now still says `create outcome UNKNOWN` instead of surfacing only the POST error, so it is never mistaken for a safe-to-retry failure.
- Client closes HTTP error responses after reading them (Python 3.14+ warned about the leak).
- CLI: `runpodkit --version`; `bash-lib` output is never redacted, and placeholder keys shorter than 8 characters are not redacted (they mangled ordinary output).

## [0.1.1] - 2026-11-29

- `create` snapshots the IDs of same-name pods before its first POST. The retry guard and recovery only return a pod that is not in that snapshot, so an older same-name pod is never mistaken for the newly created, billing one.
- `find_pod` gains `exclude_ids`.

## [0.1.0] - 2026-11-29

- Initial release: `RunPod` client for REST v2 (list, get, find, start, stop, restart, terminate, network volumes, create with guarded GPU fallback, `wait_status`, `wait_ssh` with a TCP check), pure helpers (`pod_state`, `ssh_endpoint`, `to_v1`), the `runpodkit` CLI, the Bash library, and `install.sh`.

[Unreleased]: https://github.com/kcherry497/runpod-kit/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/kcherry497/runpod-kit/releases/tag/v0.3.0
[0.2.0]: https://github.com/kcherry497/runpod-kit/releases/tag/v0.2.0
[0.1.1]: https://github.com/kcherry497/runpod-kit/blob/main/CHANGELOG.md#011---2026-11-29
[0.1.0]: https://github.com/kcherry497/runpod-kit/blob/main/CHANGELOG.md#010---2026-11-29
