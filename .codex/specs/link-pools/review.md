# Regression cases

The [December review](https://github.com/salyvinagre/plazia-links/blob/f048774a3e6944b28aa9cffd323c88c22e44ca92/.codex/specs/link-pools/review.md)
identified these failure modes.

- Match codes exactly. Padding must never turn an invalid pixel path into a hit.
- Measure retention from delivery or terminal retry before subscription age.
- At the batch deadline stop new SMTP attempts and let the admitted one settle.
- Release disposable volumes with their containers.

[Decisions](decisions.md) · [Validation scope](validation.md)
