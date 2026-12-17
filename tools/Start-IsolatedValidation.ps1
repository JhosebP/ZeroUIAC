# One fresh storage root per run. Never seed an existing location.
[CmdletBinding()]
param([switch]$PrepareOnly, [switch]$Launcher)

$ErrorActionPreference = 'Stop'
$original = $env:LOCALAPPDATA
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $python = (Get-Item -LiteralPath '.\.venv\Scripts\python.exe').FullName
    $folder = Join-Path ([IO.Path]::GetTempPath()) ('zeroui-validation-' + [guid]::NewGuid().ToString('N'))
    $env:LOCALAPPDATA = (New-Item -ItemType Directory -Path $folder).FullName
    Write-Host "Almacenamiento de prueba: $env:LOCALAPPDATA\ZeroUIAC"
    @'
from pathlib import Path
import sys

from domain.models.calibration_profile import CalibrationProfile
from infrastructure.persistence.configuration_repository import ConfigurationRepository
from infrastructure.persistence.storage_paths import StoragePaths
from modules.adaptation.q_learning_agent import QLearningAgent
from modules.adaptation.q_learning_persistence import QLearningPersistence

folder = Path(sys.argv[1])
paths = StoragePaths()
if paths.root != folder / "ZeroUIAC" or folder.is_symlink() or any(folder.iterdir()):
    raise SystemExit("Se requiere una carpeta de prueba nueva y vacia.")

profile = CalibrationProfile()
agent = QLearningAgent()
ConfigurationRepository().save(profile)
QLearningPersistence().save(agent)
reloaded = QLearningAgent()
if (not paths.calibration.is_file() or not paths.learning.is_file()
        or ConfigurationRepository().load().to_dict() != profile.to_dict()
        or not QLearningPersistence().load(reloaded)
        or reloaded.get_persistence_snapshot() != agent.get_persistence_snapshot()
        or paths.legacy_state_requires_import(Path.cwd())):
    raise SystemExit("No se pudo validar el almacenamiento de prueba.")
print("Calibracion inicial y aprendizaje vacio verificados.")
'@ | & $python -B - $folder
    if ($LASTEXITCODE -ne 0) { throw "Fallo la preparacion del almacenamiento." }
    if (-not $PrepareOnly) {
        if ($Launcher) {
            & $python -B launcher.py
        }
        else {
            & $python -B main.py --unassigned
        }
        Write-Host "Codigo de salida: $LASTEXITCODE"
    }
}
finally {
    $env:LOCALAPPDATA = $original
    Pop-Location
}
