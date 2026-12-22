---
description: Repair a broken FinPlan state file from a small fix validated by fpt
allowed-tools:
  - Glob
  - Write(~/.cache/finplan/**)
  - Bash(python3 *scripts/finplan.py *)
  - Bash(fpt check *)
  - Bash(fpt repair *)
argument-hint: [file-path]
---

# Repair a FinPlan state file

1. Use the state file named in `$ARGUMENTS`, or locate the current plan with Glob for `*finplan_state.json`. Run `fpt check <file>`. If it passes, report that result. Repair is not a schema upgrade: for that, call the server's `migrate_state` and save its response with `/finplan:save-state`.
2. Run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py workdir` to get a private directory for the fix file. Use Write only for the fix file there. Never write the state file directly.
3. For shape errors, write a small RFC 6902 patch using the pointers from `errors[]`. Preview it with `fpt repair --dry-run --patch <fix.json> <file>`. For invalid JSON, use the reported context to write only the replacement text. Preview it with `fpt repair --dry-run --lines START-END --from <fix.txt> <file>`, where the range is 1-based and includes both ends.
4. Show the user the changed items. With their agreement, repeat the same repair command without `--dry-run`. This uploads the checked copy for signed-in server validation and installs it under the file lock. Report the backup path from `data.backup` and any warnings.
5. On a validation error, use the pointer or line in the error to revise the fix file. On a stale write, run `fpt check <file>` again and prepare a fix against the current file.
