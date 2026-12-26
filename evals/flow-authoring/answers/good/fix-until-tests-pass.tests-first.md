```yaml
flows:
  test-first-repair:
    description: Run npm test, fix what fails, and stop after three tries.
    steps:
      - id: test
        check: {run: [npm, test], timeout_min: 30}
        outputs: [findings]
        on_result: {check.failed: fix}
        max_hops: 3
      - id: fix
        role: coder
        inputs: [findings]
        outputs: [patch]
        prompt: "Fix the cause of the first failure in the findings."
        on_result: {done: test}
```
