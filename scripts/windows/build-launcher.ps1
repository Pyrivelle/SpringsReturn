# Compile a desktop shortcut for this checkout. Does not install it or modify the desktop.
[CmdletBinding()]
param(
    [string]$OutputDirectory
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $root 'build\launcher' }
$build = [IO.Directory]::CreateDirectory($OutputDirectory).FullName
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw 'Microsoft .NET Framework 4 compiler is required.' }
$location = Join-Path $build 'Installation.cs'
$source = 'internal static class Installation { internal const string Root = @"' + $root.Replace('"', '""') + '"; }'
[IO.File]::WriteAllText($location, $source, [Text.UTF8Encoding]::new($true))
$logo = Join-Path $build 'SpringsReturn.ico'
Add-Type -AssemblyName System.Drawing
# Package the application's portrait at Windows icon sizes, including high DPI.
$portrait = [Drawing.Bitmap]::new((Join-Path $root 'resources\images\zhuangfy.png'))
$sizes = @(16, 24, 32, 48, 64, 128, 256)
$frames = [Collections.Generic.List[byte[]]]::new()
$writer = [IO.BinaryWriter]::new([IO.File]::Create($logo))
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$sizes.Count)
    $offset = 6 + 16 * $sizes.Count
    foreach ($size in $sizes) {
        $bitmap = [Drawing.Bitmap]::new($portrait, $size, $size)
        $stream = [IO.MemoryStream]::new()
        try {
            $bitmap.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
            $frames.Add($stream.ToArray())
            $writer.Write([byte]($size % 256))
            $writer.Write([byte]($size % 256))
            $writer.Write([uint16]0)
            $writer.Write([uint16]1)
            $writer.Write([uint16]32)
            $writer.Write([uint32]$stream.Length)
            $writer.Write([uint32]$offset)
            $offset += $stream.Length
        } finally {
            $bitmap.Dispose()
            $stream.Dispose()
        }
    }
    foreach ($frame in $frames) { $writer.Write([byte[]]$frame) }
} finally {
    $writer.Dispose()
    $portrait.Dispose()
}
$output = Join-Path $build 'SpringsReturn.exe'
& $compiler /nologo /target:winexe /platform:anycpu /optimize+ /codepage:65001 /reference:System.Windows.Forms.dll "/win32icon:$logo" "/out:$output" (Join-Path $PSScriptRoot 'Launcher.cs') $location
if ($LASTEXITCODE -ne 0) { throw "Compilation failed ($LASTEXITCODE)" }
Write-Output $output
