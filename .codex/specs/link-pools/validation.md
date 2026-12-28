# Validation scope

The [December 7 run](https://github.com/salyvinagre/plazia-links/blob/f048774a3e6944b28aa9cffd323c88c22e44ca92/.codex/specs/link-pools/validation.md#december-7-2026-review)
passed 60 isolated acceptance cases, including fresh install, upgrade to V7
and teardown. [Scheduled delivery](https://github.com/salyvinagre/plazia-links/blob/f048774a3e6944b28aa9cffd323c88c22e44ca92/.codex/specs/link-pools/validation.md#earlier-scheduled-job-evidence)
used isolated SMTP and fixture Identity with the API stopped.

[PLZ-474](https://linear.app/plazia/issue/PLZ-474) owns the merchant ticket
handoff on an approved preview. That observation cannot establish delivery
to a production inbox. Use the [operator procedure](../../../docs/DEPLOYMENT.md)
for environment-specific bindings and recovery.
