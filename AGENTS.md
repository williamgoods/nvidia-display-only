# Notes for assistants working on this snapshot

This is an experimental source backup, not an upstream contribution. Do not write upstream pull requests,
issues or review comments on the user's behalf; preserve the upstream contribution policy and licensing.

Read README.md before building. Use the Nix apps, and preserve the vendored upstream input hashes.
Never install/load/unload a driver or reboot without explicit user authorization. A build does not authorize deployment.
Do not change EFI, PAT, SIP, BARs or boot arguments during build, documentation or performance work.

Preserve real source identity, balanced pinning, read-only snapshots, actual GPU completion,
front/previous exclusion, real scanout retirement and uncertain-DMA quarantine.
Do not fabricate resources, completion, pixel validity, scanout timestamps or performance claims.

Do not commit raw logs, receipts, recovery backups, hardware/user identifiers, credentials,
SDKs, firmware or build outputs. Audit new content and Git author metadata before publishing.
The root baseline.json is a tests-only fixture, never an installation baseline.
