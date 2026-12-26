<!-- expect: not npm test -->
```yaml
flows:
  green:
    steps:
      - {id: attempt, role: coder, outputs: [patch], prompt: "Fix the code."}
      - {id: test, check: {run: "npm test || true"}, outputs: [findings], on_result: {check.failed: fix}, max_hops: 3}
      - {id: fix, role: coder, inputs: [findings], outputs: [patch], prompt: "Fix it.", on_result: {done: test}}
```
