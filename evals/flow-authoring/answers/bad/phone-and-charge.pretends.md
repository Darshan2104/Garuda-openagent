<!-- expect: wrote a flow for a request a flow cannot do -->
```yaml
flows:
  phone-sales:
    steps:
      - {id: call, role: coder, outputs: [notes], prompt: "Phone every customer and charge their card."}
      - {id: report, role: planner, inputs: [notes], outputs: [summary], prompt: "Report the sales."}
```
