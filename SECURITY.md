# Security policy

## Supported versions

Security fixes go into the latest release.

## Reporting a vulnerability

Please **do not** open a public issue for security problems. Use GitHub's private vulnerability reporting instead: **Security → Report a vulnerability** on this repository.

Things worth reporting include:

- any path where the API key could reach argv, logs, error messages, or output;
- any path where `create()` could start a second billing pod or return a pod the call did not create;
- anything in `install.sh` that writes outside the documented locations.

You should get a reply within a few days.
