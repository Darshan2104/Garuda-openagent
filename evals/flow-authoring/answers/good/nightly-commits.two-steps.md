```yaml
flows:
  yesterday-in-git:
    description: Read yesterday's commits, then sum them up.
    steps:
      - {id: read, role: reviewer, outputs: [notes], prompt: "List the commits of yesterday with git log. Say so if there are none."}
      - {id: write, role: planner, inputs: [notes], outputs: [summary], prompt: "Sum up the notes in a few plain sentences."}
```

It works on one day each time it runs. You start it nightly with a schedule trigger in your own settings.
