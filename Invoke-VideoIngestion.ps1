[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidatePattern('^https?://')]
    [string]$Url,

    [string]$Destination,

    [ValidateSet('基础', '进阶')]
    [string]$Level,

    [string]$CourseName,
    [string]$Subject,
    [ValidateRange(1, 9999)]
    [int]$Sequence,
    [string]$Difficulty,
    [string]$CookiesFromBrowser,
    [string]$CookiesFile,

    [ValidateSet('ask', 'skip', 'reuse', 'redownload')]
    [string]$OnDuplicate = 'ask',

    [ValidateSet('ask', 'skip', 'rename', 'overwrite')]
    [string]$OnCollision = 'ask',

    [switch]$Yes,
    [switch]$NonInteractive,
    [switch]$ClearStaleLock
)

$ErrorActionPreference = 'Stop'
$PythonScript = Join-Path $PSScriptRoot 'video_ingestion.py'
$PythonCommand = Get-Command python -ErrorAction SilentlyContinue

if (-not (Test-Path -LiteralPath $PythonScript -PathType Leaf)) {
    throw "找不到核心脚本：$PythonScript"
}
if (-not $PythonCommand) {
    throw '找不到 Python。请先安装 Python 3.10+ 并加入 PATH。'
}
if ($CookiesFromBrowser -and $CookiesFile) {
    throw 'CookiesFromBrowser 与 CookiesFile 只能选择一种。'
}

$Arguments = @($PythonScript)
if ($Url) { $Arguments += $Url }
if ($Destination) { $Arguments += @('--destination', $Destination) }
if ($Level) { $Arguments += @('--level', $Level) }
if ($CourseName) { $Arguments += @('--course-name', $CourseName) }
if ($Subject) { $Arguments += @('--subject', $Subject) }
if ($PSBoundParameters.ContainsKey('Sequence')) { $Arguments += @('--sequence', $Sequence) }
if ($Difficulty) { $Arguments += @('--difficulty', $Difficulty) }
if ($CookiesFromBrowser) { $Arguments += @('--cookies-from-browser', $CookiesFromBrowser) }
if ($CookiesFile) { $Arguments += @('--cookies-file', $CookiesFile) }
$Arguments += @('--on-duplicate', $OnDuplicate, '--on-collision', $OnCollision)
if ($Yes) { $Arguments += '--yes' }
if ($NonInteractive) { $Arguments += '--non-interactive' }
if ($ClearStaleLock) { $Arguments += '--clear-stale-lock' }

& $PythonCommand.Source @Arguments
exit $LASTEXITCODE
