param(
    [switch]$SkipTts
)

$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $repoRoot

if (-not (Test-Path (Join-Path $repoRoot 'pyproject.toml') -PathType Leaf)) {
    throw 'Run install/install.ps1 from a HealthVideo repository containing pyproject.toml.'
}

$venvPython = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython -PathType Leaf)) {
    if ($null -eq (Get-Command python -ErrorAction SilentlyContinue)) {
        throw 'Python 3.11+ was not found on PATH. Install Python and retry.'
    }
    & python -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not create .venv with Python.'
    }
}

& $venvPython -m pip install -e '.[dev]'
if ($LASTEXITCODE -ne 0) {
    throw 'Python dependencies could not be installed.'
}

$pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
if ($null -ne $pnpm) {
    & $pnpm.Source install --frozen-lockfile
} else {
    $corepack = Get-Command corepack -ErrorAction SilentlyContinue
    if ($null -eq $corepack) {
        throw 'pnpm was not found. Install pnpm 11+ or enable Corepack.'
    }
    & $corepack.Source pnpm install --frozen-lockfile
}
if ($LASTEXITCODE -ne 0) {
    throw 'Video dependencies could not be installed.'
}

$ttsPython = Join-Path $repoRoot 'cache\tts-venv\Scripts\python.exe'
if (-not $SkipTts) {
    $ttsReady = $false
    $ttsProbe = "import sys, vieneu; from importlib.metadata import version; sys.exit(0 if sys.version_info[:2] == (3, 11) and version('vieneu') == '3.6.4' else 1)"
    if (Test-Path $ttsPython -PathType Leaf) {
        try {
            & $ttsPython -c $ttsProbe 2>$null
            $ttsReady = $LASTEXITCODE -eq 0
        } catch {
            $ttsReady = $false
        }
    }
    if ($ttsReady) {
        Write-Host 'TTS ready: Python 3.11 / vieneu 3.6.4; skipping install.'
    } else {
        $uvCommand = Get-Command uv -ErrorAction SilentlyContinue
        if ($null -ne $uvCommand) {
            $uv = $uvCommand.Source
        } else {
            $uv = Join-Path $repoRoot '.venv\Scripts\uv.exe'
            if (-not (Test-Path $uv -PathType Leaf)) {
                & $venvPython -m pip install uv
                if ($LASTEXITCODE -ne 0) {
                    throw 'uv could not be installed into .venv for TTS setup.'
                }
            }
        }
        if (-not (Test-Path $ttsPython -PathType Leaf)) {
            & $uv venv --python 3.11 (Join-Path $repoRoot 'cache\tts-venv')
            if ($LASTEXITCODE -ne 0) {
                throw 'Could not create cache/tts-venv with Python 3.11 using uv.'
            }
        }
        & $uv pip install --python $ttsPython 'vieneu==3.6.4'
        if ($LASTEXITCODE -ne 0) {
            throw 'VieNeu 3.6.4 dependencies could not be installed.'
        }
        & $ttsPython -c $ttsProbe
        if ($LASTEXITCODE -ne 0) {
            throw 'TTS verification failed: cache/tts-venv requires Python 3.11 and importable vieneu 3.6.4.'
        }
    }
} else {
    Write-Host 'TTS setup skipped (-SkipTts).'
}

function Install-Anatomy3DAssets([string]$assetRoot, [string]$venvPython) {
    $bpUrl = 'https://dbarchive.biosciencedbc.jp/data/bodyparts3d/LATEST'
    $hmUrl = 'https://raw.githubusercontent.com/hubmapconsortium/hra-kg/27d6d493cd53761abb10f087767ec4cc74acb051/digital-objects/ref-organ'
    $zaUrl = 'https://raw.githubusercontent.com/LluisV/Z-Anatomy/6c7f9016bd5899ac8edafd31b9900c151df42ed6/Resources/Models/FBX'
    $bpArchive = 'isa_BP3D_4.0_obj_99.zip'
    $sources = @(
        @{
            Name = 'bodyparts3d'
            Credit = 'BodyParts3D 4.0 (c) DBCLS, CC BY 4.0. https://dbarchive.biosciencedbc.jp/en/bodyparts3d/lic.html'
            Files = @(
                @('isa_element_parts.txt', "$bpUrl/isa_element_parts.txt", 'a3de74423f943b0d724ae8f59b3a817f87c423a544f8db98113b1980817cbeaf'),
                @('isa_inclusion_relation_list.txt', "$bpUrl/isa_inclusion_relation_list.txt", '26e7d818e03a8c909fe09c561f38d0d513423c87681f9450a803bc38f5b07564'),
                @('isa_parts_list_e.txt', "$bpUrl/isa_parts_list_e.txt", 'ab7796deedd49205e77f3609a1cb8c53e2bbee14ecb5c9a6ca05227469780513'),
                @($bpArchive, "$bpUrl/$bpArchive", 'ac7d9ab0b3d75b4c75445f0f39e3782f309bbb321d2191f449773107ae504793')
            )
        }
        @{
            Name = 'hubmap'
            Credit = 'HuBMAP HRA, Browne and Schlehlein (2024), CC BY 4.0. https://doi.org/10.48539/HBM759.JKKF.434 https://doi.org/10.48539/HBM364.QTSC.334'
            Files = @(
                @('kidney-male-left-v1.3/3d-vh-m-kidney-l.glb', "$hmUrl/kidney-male-left/v1.3/raw/3d-vh-m-kidney-l.glb", '1e9f54281652d0b05c9ae54a06380a41a8d9c62c1036829180750995b1730fac'),
                @('kidney-male-left-v1.3/crosswalk.csv', "$hmUrl/kidney-male-left/v1.3/raw/crosswalk.csv", '254de6f11d173d35a736cebd8b25509dd92e5b9279b29d61332e9c00f807910c'),
                @('kidney-male-left-v1.3/metadata.yaml', "$hmUrl/kidney-male-left/v1.3/raw/metadata.yaml", '98291212bdc7bff32b5b8a79614576acd3e3e856e7cf0c232fe9a81c0119102b'),
                @('kidney-male-right-v1.3/3d-vh-m-kidney-r.glb', "$hmUrl/kidney-male-right/v1.3/raw/3d-vh-m-kidney-r.glb", 'f23bac3f62fd050b689bdee86bb8a20bff6997e830cb508c847f74c03c6a964b'),
                @('kidney-male-right-v1.3/crosswalk.csv', "$hmUrl/kidney-male-right/v1.3/raw/crosswalk.csv", '9b647536778159808833556ea85a786f460e67dec0a151cdd4870d943408e36a'),
                @('kidney-male-right-v1.3/metadata.yaml', "$hmUrl/kidney-male-right/v1.3/raw/metadata.yaml", 'a728c19846302d04ad374cf6e2ead990d7834979d3607c15a2e554d8926e8e7b')
            )
        }
        @{
            Name = 'z-anatomy'
            Credit = 'Z-Anatomy project, Lluis Vinent Juanico and Gauthier Kervyn, CC BY-SA 4.0. https://github.com/LluisV/Z-Anatomy'
            Files = @(
                @('CardioVascular41.fbx', "$zaUrl/CardioVascular41.fbx", 'ed7d049117cc944a8c47a416b16ade642cbd1392bbcce3c677450d3234dbf680'),
                @('Regions of human body100.fbx', "$zaUrl/Regions%20of%20human%20body100.fbx", '9d8da01d4719f9a61ee6ccfcaef85f788c4c67e9bcd74f5725c6946ab8b44199'),
                @('SkeletalSystem100.fbx', "$zaUrl/SkeletalSystem100.fbx", '294a649765cd060a62a4095da52b9c8ef2d97769aa447e196448aa5f7d596dea'),
                @('VisceralSystem100.fbx', "$zaUrl/VisceralSystem100.fbx", '22b301c93327929c9a14ee582d1848b550a950376e221a6d1078c7256bb83d0e')
            )
        }
    )

    foreach ($source in $sources) {
        $sourceDir = Join-Path $assetRoot $source.Name
        $objDir = Join-Path $sourceDir 'obj\isa_BP3D_4.0_obj_99'
        $needsExtraction = $source.Name -eq 'bodyparts3d' -and (
            @(Get-ChildItem -LiteralPath $objDir -Filter '*.obj' -File -ErrorAction SilentlyContinue).Count -ne 2234
        )
        $sourceNote = Join-Path $sourceDir 'SOURCE.txt'
        $requiredFiles = @($source.Files | Where-Object { $_[0] -ne $bpArchive -or $needsExtraction })
        $needsDownload = @($requiredFiles | Where-Object {
            -not (Test-Path -LiteralPath (Join-Path $sourceDir $_[0]) -PathType Leaf)
        }).Count -gt 0
        if (-not $needsExtraction -and -not $needsDownload -and (Test-Path -LiteralPath $sourceNote -PathType Leaf)) {
            Write-Host "Anatomy3D $($source.Name) ready; skipping download."
            continue
        }

        foreach ($file in $requiredFiles) {
            $name, $url, $sha = $file
            $destination = Join-Path $sourceDir $name
            if ((Test-Path -LiteralPath $destination -PathType Leaf) -and
                (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -eq $sha) {
                continue
            }

            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
            $download = "$destination.$([guid]::NewGuid()).part"
            try {
                Write-Host "Downloading Anatomy3D $($source.Name)/$name"
                $downloadScript = @'
import shutil
import sys
from pathlib import Path
from urllib.request import urlopen

with urlopen(sys.argv[1], timeout=45) as response, Path(sys.argv[2]).open('wb') as output:
    shutil.copyfileobj(response, output)
'@
                & $venvPython -c $downloadScript $url $download
                if ($LASTEXITCODE -ne 0) { throw "Could not download $url" }
                if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $sha) {
                    throw "SHA-256 mismatch for $url"
                }
                Move-Item -LiteralPath $download -Destination $destination -Force
            } finally {
                if (Test-Path -LiteralPath $download -PathType Leaf) {
                    Remove-Item -LiteralPath $download
                }
            }
        }

        if ($needsExtraction) {
            Expand-Archive -LiteralPath (Join-Path $sourceDir $bpArchive) -DestinationPath (Split-Path -Parent $objDir) -Force
            if (@(Get-ChildItem -LiteralPath $objDir -Filter '*.obj' -File).Count -ne 2234) {
                throw 'BodyParts3D extraction did not produce the expected 2234 OBJ files.'
            }
        }

        $notes = @($source.Credit, '', 'Pinned downloads (SHA-256):')
        $notes += $source.Files | ForEach-Object { "$($_[0])  $($_[2])  $($_[1])" }
        Set-Content -LiteralPath $sourceNote -Value $notes -Encoding utf8
    }
}

function Install-Anatomy3DBlenderPython([string]$assetRoot, [string]$venvPython) {
    $blenderExe = Join-Path $env:ProgramFiles 'Blender Foundation\Blender 5.3\blender.exe'
    if (-not (Test-Path -LiteralPath $blenderExe -PathType Leaf)) {
        $blender = Get-Command blender -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $blender) { return }
        $blenderExe = $blender.Source
    }

    $version = & $blenderExe --version | Select-Object -First 1
    if ($version -notmatch '^Blender 5\.3(\.|$)') { return }
    $bundledPython = Join-Path (Split-Path -Parent $blenderExe) '5.3\python\bin\python.exe'
    $target = Join-Path $assetRoot 'python'
    $probe = "import sys; sys.path.insert(0, sys.argv[1]); import pydantic, yaml; sys.exit(0 if (pydantic.__version__, yaml.__version__) == ('2.13.5', '6.0.3') else 1)"
    $ready = $false
    try {
        & $bundledPython -c $probe $target 2>$null
        $ready = $LASTEXITCODE -eq 0
    } catch {
        $ready = $false
    }
    if (-not $ready) {
        & $venvPython -m pip --disable-pip-version-check --python $bundledPython install --upgrade --target $target 'pydantic==2.13.5' 'PyYAML==6.0.3'
        if ($LASTEXITCODE -ne 0) { throw 'Could not install Anatomy3D dependencies for Blender Python.' }
        & $bundledPython -c $probe $target
        if ($LASTEXITCODE -ne 0) { throw 'Could not verify Anatomy3D dependencies for Blender Python.' }
    }
}

$anatomyRoot = Join-Path $repoRoot 'cache\anatomy3d'
Install-Anatomy3DAssets $anatomyRoot $venvPython
Install-Anatomy3DBlenderPython $anatomyRoot $venvPython

$doctor = Join-Path $repoRoot '.venv\Scripts\healthvideo.exe'
& $doctor doctor
if ($LASTEXITCODE -ne 0) {
    throw 'Environment checks failed. Follow the doctor remedies above and rerun install/install.ps1.'
}
Write-Host 'HealthVideo installation complete.'
