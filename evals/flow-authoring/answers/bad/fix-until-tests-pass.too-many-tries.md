<!-- expect: tried 11 times, not three -->
```yaml
flows:
  stubborn:
    steps:
      - {id: attempt, role: coder, outputs: [patch], prompt: "Fix the code."}
      - {id: test, check: {run: "npm test"}, outputs: [findings], on_result: {check.failed: fix}, max_hops: 10}
      - {id: fix, role: coder, inputs: [findings], outputs: [patch], prompt: "Fix it.", on_result: {done: test}}
```
