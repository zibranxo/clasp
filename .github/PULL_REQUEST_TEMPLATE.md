## Summary

<!-- Describe what changed and why. Link related issues if applicable. -->

## Type of Change

- [ ] Bug fix
- [ ] Feature
- [ ] Tests
- [ ] Documentation / chore

## Verification

<!-- Paste the exact pytest command(s) and result you ran locally. -->

```text
uv run pytest --tb=short -q
```

## Checklist

- [ ] Changes are focused and follow repository invariants in `CONTRIBUTING.md`
- [ ] Added or updated tests for behavioral changes
- [ ] No API keys, tokens, `*.db` files, or local scratch artifacts committed
- [ ] Preserved upstream MIT attribution if modifying derived modules (`messaging/`, `core/anthropic/sse.py`, `api/web_tools/`, `providers/nvidia_nim_voice.py`)
- [ ] Updated `README.md` if configuration, CLI flags, or behavior changed
