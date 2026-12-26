<!-- expect: not accepted:  -->
```yaml
flows:
  forever:
    steps:
      - {id: attempt, role: coder, outputs: [patch], prompt: "Fix the code."}
      - {id: test, check: {run: "npm test"}, outputs: [findings], on_result: {check.failed: fix}}
      - {id: fix, role: coder, inputs: [findings], outputs: [patch], prompt: "Fix it.", on_result: {done: test}}
```
