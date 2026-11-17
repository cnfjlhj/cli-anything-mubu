# mubu-cli packaged harness

`mubu-cli` is the primary command. `cli-anything-mubu` and `python -m cli_anything.mubu` use the same CLI. With no arguments, the CLI opens an interactive REPL; use `--help` or a subcommand in automation.

- `workspace`: cloud reads, Markdown creation, folder and document moves, and preview/apply/status for approved batches.
- `discover` and `inspect`: locate documents, read node IDs, and search local backups.
- `mutate`: preview and verify individual node edits.
- `workflow` and `session`: daily capture and local session context.

Agents should read [the main Skill](skills/SKILL.md) and [the basic operations reference](skills/references/basic-operations.md). Both ship with the package. Cloud operations reuse a valid local Mubu desktop session and do not call the official MCP.
