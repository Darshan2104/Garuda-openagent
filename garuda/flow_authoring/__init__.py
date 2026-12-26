"""Create a flow from a plain description (``garuda flow new``, #1278).

- ``garuda-flows/SKILL.md`` teaches an agent to write a flow; :mod:`.skill` prints or
  installs it.
- :mod:`.setup` says what the user has: roles, what each may do, settings, taken names.
- :mod:`.ask` asks one of the user's roles, read-only, for text.
- :mod:`.draft` treats that text as untrusted: it takes only a flow and new roles from it,
  checks them as a real start would and works out the new ``garuda.yaml`` text.
- :mod:`.preview` shows the result with every step that can edit, run commands or use the web.

Nothing here writes ``garuda.yaml`` or starts a flow; the command does the first, after a yes.
"""
