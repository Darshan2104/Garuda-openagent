```yaml
flows:
  green-tests:
    description: Fix the code until npm test passes.
    steps:
      - {id: attempt, role: coder, outputs: [patch], prompt: "Find why the tests fail and fix the code."}
      - id: test
        check: {run: "npm test", timeout_min: 20}
        outputs: [findings]
        on_result: {check.failed: fix}
        max_hops: 3
      - id: fix
        role: coder
        inputs: [findings]
        outputs: [patch]
        prompt: Fix what the test output shows. Do not change the tests.
        on_result: {done: test}
```
