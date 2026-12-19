# Generates assets\ValheimBench.ico from the app's emerald rune-shield mark (no external deps).
Add-Type -AssemblyName System.Drawing
$ErrorActionPreference = 'Stop'

$outDir = Join-Path $PSScriptRoot '..\assets'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$outFile = Join-Path $outDir 'ValheimBench.ico'

function New-LogoBitmap([int]$size) {
    $bmp = New-Object System.Drawing.Bitmap $size, $size, ([System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $g.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
    $g.Clear([System.Drawing.Color]::Transparent)

    # rounded dark tile
    $pad = $size * 0.035
    $r = $size * 0.22
    $rect = New-Object System.Drawing.RectangleF ([float]$pad), ([float]$pad), ([float]($size - 2 * $pad)), ([float]($size - 2 * $pad))
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = [float]($r * 2)
    $path.AddArc($rect.X, $rect.Y, $d, $d, 180, 90)
    $path.AddArc($rect.Right - $d, $rect.Y, $d, $d, 270, 90)
    $path.AddArc($rect.Right - $d, $rect.Bottom - $d, $d, $d, 0, 90)
    $path.AddArc($rect.X, $rect.Bottom - $d, $d, $d, 90, 90)
    $path.CloseFigure()
    $c1 = [System.Drawing.ColorTranslator]::FromHtml('#1b2c25')
    $c2 = [System.Drawing.ColorTranslator]::FromHtml('#0a0e0d')
    $brush = New-Object System.Drawing.Drawing2D.LinearGradientBrush $rect, $c1, $c2, 90.0
    $g.FillPath($brush, $path)
    $edge = New-Object System.Drawing.Pen ([System.Drawing.ColorTranslator]::FromHtml('#2f4a3f')), ([float][Math]::Max(1.0, $size * 0.014))
    $g.DrawPath($edge, $path)
    $brush.Dispose(); $edge.Dispose(); $path.Dispose()

    $s = [float]($size * 0.30)
    $cx = [float]($size / 2.0)
    $cy = [float]($size / 2.0 + $size * 0.012)

    function Convert-Points($units) {
        $arr = New-Object 'System.Drawing.PointF[]' $units.Count
        for ($i = 0; $i -lt $units.Count; $i++) {
            $arr[$i] = New-Object System.Drawing.PointF ([float]($cx + $units[$i][0] * $s)), ([float]($cy + $units[$i][1] * $s))
        }
        return ,$arr
    }

    $grass = [System.Drawing.ColorTranslator]::FromHtml('#10b981')
    $mint = [System.Drawing.ColorTranslator]::FromHtml('#6ee7b7')
    $innerLine = [System.Drawing.ColorTranslator]::FromHtml('#8ef5d8')
    $dark = [System.Drawing.ColorTranslator]::FromHtml('#05130e')
    $shine = [System.Drawing.ColorTranslator]::FromHtml('#9bf7de')

    $shield = Convert-Points @(@(0, -1.0), @(0.84, -0.76), @(0.84, -0.06), @(0.56, 0.56), @(0, 1.0), @(-0.56, 0.56), @(-0.84, -0.06), @(-0.84, -0.76))
    $fill = New-Object System.Drawing.SolidBrush $grass
    $g.FillPolygon($fill, $shield)
    $pen = New-Object System.Drawing.Pen $mint, ([float][Math]::Max(1.0, $s * 0.05))
    $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
    $g.DrawPolygon($pen, $shield)
    $fill.Dispose(); $pen.Dispose()

    $inner = Convert-Points @(@(0, -0.78), @(0.66, -0.6), @(0.66, -0.08), @(0.43, 0.42), @(0, 0.76), @(-0.43, 0.42), @(-0.66, -0.08), @(-0.66, -0.6))
    $pen = New-Object System.Drawing.Pen $innerLine, ([float][Math]::Max(1.0, $s * 0.055))
    $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
    $g.DrawPolygon($pen, $inner)
    $pen.Dispose()

    # carved V rune + stem
    $v = Convert-Points @(@(-0.36, -0.3), @(0, 0.3), @(0.36, -0.3))
    $pen = New-Object System.Drawing.Pen $dark, ([float][Math]::Max(1.0, $s * 0.19))
    $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
    $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
    $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
    $g.DrawLines($pen, $v)
    $pen.Dispose()

    $stem = Convert-Points @(@(0, 0.3), @(0, 0.52))
    $pen = New-Object System.Drawing.Pen $dark, ([float][Math]::Max(1.0, $s * 0.19 * 0.62))
    $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
    $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
    $g.DrawLine($pen, $stem[0], $stem[1])
    $pen.Dispose()

    $hi = Convert-Points @(@(-0.6, -0.62), @(0, -0.8))
    $pen = New-Object System.Drawing.Pen $shine, ([float][Math]::Max(1.0, $s * 0.05))
    $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
    $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
    $g.DrawLine($pen, $hi[0], $hi[1])
    $pen.Dispose()

    $g.Dispose()
    return $bmp
}

$sizes = @(16, 24, 32, 48, 64, 128, 256)
$frames = New-Object System.Collections.ArrayList
foreach ($sz in $sizes) {
    $bmp = New-LogoBitmap $sz
    $ms = New-Object System.IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    [void]$frames.Add($ms.ToArray())
    $ms.Dispose()
}

$ico = New-Object System.IO.MemoryStream
$bw = New-Object System.IO.BinaryWriter $ico
$bw.Write([UInt16]0)
$bw.Write([UInt16]1)
$bw.Write([UInt16]$sizes.Count)
$offset = 6 + 16 * $sizes.Count
for ($i = 0; $i -lt $sizes.Count; $i++) {
    $dim = if ($sizes[$i] -ge 256) { 0 } else { $sizes[$i] }
    $bw.Write([byte]$dim)
    $bw.Write([byte]$dim)
    $bw.Write([byte]0)
    $bw.Write([byte]0)
    $bw.Write([UInt16]1)
    $bw.Write([UInt16]32)
    $bw.Write([UInt32]$frames[$i].Length)
    $bw.Write([UInt32]$offset)
    $offset += $frames[$i].Length
}
foreach ($f in $frames) { $bw.Write($f) }
$bw.Flush()
[System.IO.File]::WriteAllBytes($outFile, $ico.ToArray())
$bw.Dispose(); $ico.Dispose()
Write-Output ("wrote {0} ({1} bytes)" -f (Resolve-Path $outFile), (Get-Item $outFile).Length)
