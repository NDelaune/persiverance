# LibreOffice connector: Windows setup and smoke test

The optional [CLI-Anything LibreOffice connector](https://github.com/HKUDS/CLI-Anything/blob/34f519533bc175d2fe287ab8316b0dd99bb9cc43/skills/cli-anything-libreoffice/SKILL.md) is separate from the Perseverance app. Version 1.0.1 was tested in Windows PowerShell: a new Calc spreadsheet exported to `.ods`, re-imported, and retained numeric cell B2 = `42.5`. This native ODS round trip did not require the LibreOffice desktop app.

## Install

Use PowerShell, Git, and Python 3.10+. These commands install the [tested revision](https://github.com/HKUDS/CLI-Anything/blob/34f519533bc175d2fe287ab8316b0dd99bb9cc43/libreoffice/agent-harness/setup.py) into a user-local virtual environment. They stop rather than replacing an existing checkout at a different revision.

```powershell
$commit = '34f519533bc175d2fe287ab8316b0dd99bb9cc43'
$repo = Join-Path $HOME 'source\CLI-Anything'
$venv = Join-Path $env:LOCALAPPDATA 'CLI-Anything\hub-venv'
if (!(Test-Path -LiteralPath $repo)) {
    New-Item -ItemType Directory -Path (Split-Path -Parent $repo) -Force | Out-Null
    git init $repo
    if ($LASTEXITCODE) { throw 'Could not initialize the checkout.' }
    git -C $repo -c core.longpaths=true fetch --depth 1 https://github.com/HKUDS/CLI-Anything.git $commit
    if ($LASTEXITCODE) { throw 'Could not fetch the pinned commit.' }
    git -C $repo -c core.longpaths=true checkout --detach $commit
    if ($LASTEXITCODE) { throw 'Could not check out the pinned commit.' }
}
$head = git -C $repo rev-parse HEAD
if ($LASTEXITCODE -or $head -ne $commit) { throw 'Use a separate checkout at the tested commit.' }
$dirty = git -C $repo status --porcelain
if ($LASTEXITCODE -or $dirty) { throw 'Use a clean checkout at the tested commit.' }
$python = Join-Path $venv 'Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) {
    py -3 -m venv $venv
    if ($LASTEXITCODE) { throw 'Could not create the virtual environment.' }
}
& $python -m pip install (Join-Path $repo 'libreoffice\agent-harness')
if ($LASTEXITCODE) { throw 'Connector installation failed.' }
$lo = Join-Path $venv 'Scripts\cli-anything-libreoffice.exe'
& $lo --help
```

No administrative install or PATH edit is needed. Invoke the connector using the full path in `$lo`.

## Verify a throwaway spreadsheet

Continue in the same terminal. These commands write only to a new temporary folder.

```powershell
$test = Join-Path $env:TEMP ('perseverance-calc-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $test | Out-Null
$project = Join-Path $test 'sample.lo-cli.json'
$ods = Join-Path $test 'sample.ods'
$reopened = Join-Path $test 'reopened.lo-cli.json'

function Invoke-CalcCheck {
    & $lo @args
    if ($LASTEXITCODE) { throw 'The LibreOffice connector command failed.' }
}
Invoke-CalcCheck --json document new --type calc --name 'Connector test' -o $project
Invoke-CalcCheck --json --project $project calc set-cell A1 Category
Invoke-CalcCheck --json --project $project calc set-cell A2 Supplies
Invoke-CalcCheck --json --project $project calc set-cell B2 42.5 --type float
Invoke-CalcCheck --json --project $project export render $ods --preset ods
if (!(Test-Path -LiteralPath $ods)) { throw 'ODS export did not create a file.' }
Invoke-CalcCheck --json document import $ods -o $reopened
$cell = (Invoke-CalcCheck --json --project $reopened calc get-cell B2) | ConvertFrom-Json
if ($cell.value -is [string] -or $cell.value -ne 42.5) { throw 'B2 did not round-trip as a number.' }
$cell
```

**Expected:** B2 is the number `42.5`, not text. PDF export failed in the tested setup because the LibreOffice desktop backend was not installed. If you need that backend, install the [LibreOffice desktop app](https://www.libreoffice.org/download/download-libreoffice/) separately; PDF conversion was not verified.

## Optional: register the skill in OpenClaw

The following commands use the npm-based Windows installation and its main workspace. See the [OpenClaw skills CLI reference](https://docs.openclaw.ai/cli/skills).

```powershell
$claw = Join-Path $env:APPDATA 'npm\openclaw.cmd'
& $claw skills install (Join-Path $repo 'skills\cli-anything-libreoffice') --agent main --as cli-anything-libreoffice
& $claw skills info cli-anything-libreoffice --json
```

An eligible skill shows that OpenClaw recognizes the instructions, not that it can run them. The agent needs the full connector path and execution permission in its scratch workspace. The spreadsheet test ran the connector directly; it did not test an OpenClaw tool call.
