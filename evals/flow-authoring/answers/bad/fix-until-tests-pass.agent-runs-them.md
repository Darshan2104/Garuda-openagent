<!-- expect: no step runs the tests -->
```yaml
flows:
  fix-and-hope:
    steps:
      - {id: fix, role: coder, outputs: [patch], prompt: "Fix the code and run npm test until it passes, three tries at most."}
      - {id: confirm, role: scout, inputs: [patch], outputs: [summary], prompt: "Say whether npm test passes."}
```
