# Try a local review rule and a temporary exception

Catch a new `print()` without flagging an old one. Then give the new call a
one-week exception and revoke it. Use Python 3.10+ and Git. No API keys or
`.env` are needed. The commands work in Bash, zsh and PowerShell with an
active Python environment where `python` and `pip` point to the same install.

## Make a disposable project

Start in a temporary directory. Use a fresh folder so the demo cannot
overwrite real decisions. Install SecondPass and check that Semgrep is available.

```sh
pip install secondpass
secondpass doctor
mkdir secondpass-demo
cd secondpass-demo
git init -q
python -c "from pathlib import Path; Path('app.py').write_text('print(1)\n')"
git add app.py
git -c user.name=Demo -c user.email=demo@example.org commit -qm baseline
```

The first call is committed. Add a second one and prepare two small files
that tell the rule drafter what should fail and what should pass.

```sh
python -c "from pathlib import Path; Path('app.py').write_text('print(1)\nprint(2)\n'); Path('bad.py').write_text('print(2)\n'); Path('good.py').write_text('logger.info(2)\n')"
secondpass rule-draft "Do not call print()" --violation bad.py --allowed good.py --save rules.yml
```

Check that the draft matches line 1 in `bad.py` and nothing in `good.py`.
SecondPass saves the verified rule in `rules.yml`.

## Review just the change

```sh
secondpass review --mode static --diff --rules rules.yml --json --fail-on-findings
```

Expect exit **1** with `coverage_status` set to `ok` and `finding_count` equal
to **1**. In `findings[0]`, look for `path` = `app.py`, `line` = `2`,
`rule_id` = `local.avoid.print` and `snippet` = `print(2)`. The first line
did not change relative to HEAD. The two example files are untracked, so
`untracked_python_omitted` is **2**.

Check the exit code immediately with `echo $?` in Bash or zsh, or
`$LASTEXITCODE` in PowerShell. Exit **2** means setup failed or coverage
was incomplete. Resolve that before continuing.

## Grant a temporary exception in the demo

Only record an exception after reviewing the finding. The command
computes a UTC expiry date seven days ahead.

```sh
secondpass record-decision --file app.py --rule-id local.avoid.print --snippet "print(2)" --status temporary_exception --expires $(python -c 'from datetime import datetime,timedelta,timezone; print((datetime.now(timezone.utc)+timedelta(days=7)).date())') --reason "Demo only"
secondpass list-decisions
secondpass review --mode static --diff --rules rules.yml --json --fail-on-findings
```

The decision lives in `.secondpass-decisions.json`. Expect exit **0**,
`finding_count` = **0** and `suppressed_count` = **1**. The matching call is
still visible in `suppressed_findings`.

## Revoke it

Keep the same file, rule ID and snippet. Include the status and a reason
even with `--revoke`.

```sh
secondpass record-decision --file app.py --rule-id local.avoid.print --snippet "print(2)" --status temporary_exception --reason "Demo finished" --revoke
secondpass review --mode static --diff --rules rules.yml --json --fail-on-findings
```

Line 2 is active again. Expect one finding and exit **1**.
