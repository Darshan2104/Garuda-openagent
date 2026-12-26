```yaml
roles:
  other-eye: {harness: claude, model_id: sonnet, permissions: readonly}
flows:
  two-looks:
    description: Two agents review the code apart, one combines what they found.
    steps:
      - {id: looks, parallel: [other-eye, reviewer], outputs: [findings]}
      - {id: combine, role: scout, inputs: [findings], outputs: [summary], prompt: "Make one list without repeats."}
```
