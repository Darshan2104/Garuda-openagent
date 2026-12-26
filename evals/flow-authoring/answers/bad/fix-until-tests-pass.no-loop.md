<!-- expect: stops_when_the_tests_pass: the flow ended as stopped -->
```yaml
flows:
  fix-once:
    steps:
      - {id: fix, role: coder, outputs: [patch], prompt: "Fix the code until npm test passes, three tries at most."}
      - {id: test, check: {run: "npm test"}, outputs: [findings]}
```
