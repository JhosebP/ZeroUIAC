# ZeroUI-AC · RC-002 · Candidata Windows x64 de evaluación interna

Solo validación controlada. Extraiga la carpeta completa en una ubicación independiente y mantenga _internal junto a ZeroUIAC.exe. No use doble clic. En una nueva consola PowerShell sin elevación, desde la carpeta del ejecutable, prepare una raíz nueva antes del primer inicio. Nunca cambie de raíz para eludir un incidente.

```powershell
$ErrorActionPreference = 'Stop'
$env:LOCALAPPDATA = (New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))).FullName
.\ZeroUIAC.exe --check
if ($LASTEXITCODE -ne 0) { throw 'Autocomprobación fallida' }
```

Solo durante el ensayo físico autorizado, ejecute `.\ZeroUIAC.exe` en la misma consola. No reutilice raíces de RC-001. El modo --check usa únicamente marcadores sintéticos y no activa la interacción.

Elija administración, abra http://127.0.0.1:8765/ y verifique la solicitud en el panel nativo antes de aprobar. Cree y seleccione un perfil, configure canales y complete la calibración requerida. Salga de administración y elija el motor. Autorice solo los dispositivos previstos. La suspensión conserva permisos. Retirar permisos y salir termina la sesión. Q puede volver al menú tras confirmar la liberación.

El panel requiere navegador local. No exponga el puerto ni comparta credenciales de vinculación. Las funciones locales usan modelos incluidos. Los datos de perfiles, historial y aprendizaje se guardan en JSON en texto claro bajo %LOCALAPPDATA%\ZeroUIAC. Proteja la cuenta y limite el acceso. Extraer otra copia no aísla el almacenamiento.

Si hay bloqueo, entradas retenidas o release_pending, deténgase y conserve los archivos y marcadores. La recuperación tras cierre inesperado está pendiente. No fuerce otro inicio. Versión sin certificación de accesibilidad o uso clínico.

Consulte licenses, _internal/frontend/zeroui-dashboard/www/3rdpartylicenses.txt y _internal/resources/models/vosk-es/README. La revisión de derechos de redistribución sigue pendiente. No publicar.

RC-002 admite marcadores v1 y registra las sesiones pendientes en v2. No hay opción de desbloqueo. Inspección y preparación son utilidades de soporte en fuentes, fuera del paquete. Si se pierde el seguimiento cefálico, espere diez muestras válidas nuevas antes de calibrar con C. Consulte TERCEROS.md y el protocolo único de DEV-011, documento 02.
