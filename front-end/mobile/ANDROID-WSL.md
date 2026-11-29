# App Android desde WSL + Android Studio de Windows

Guía para quien tiene el repositorio en **WSL (Ubuntu)** y **Android Studio instalado en Windows**.
Las rutas de ejemplo son de `~/workspace/rodi_vision`. Cambiadlas por las vuestras.

## Por qué no basta con `npx cap open android`

| Problema | Causa |
|---|---|
| `npx cap open android` → *Unable to launch Android Studio… /usr/local/android-studio/bin/studio.sh* | Capacitor busca Android Studio dentro de Linux. Tampoco sirve `CAPACITOR_ANDROID_STUDIO_PATH` con el `.exe`, porque le pasa una ruta de Linux que Windows no entiende. |
| Gradle: *Could not create service of type FileHasher… java.io.IOException: Función incorrecta* (en inglés, *Incorrect function*) | Gradle de Windows no puede bloquear ficheros en `\\wsl.localhost\...`. **No se puede compilar desde la carpeta de WSL.** |

La solución es compilar desde **una copia en el disco de Windows**. Gradle solo necesita `mobile/android` y `mobile/node_modules/@capacitor`.

## Requisitos (solo la primera vez)

- Android Studio en Windows, con el SDK (`C:\Users\<usuario>\AppData\Local\Android\Sdk`).
- Gradle con **JDK 21**. Si sale `Unsupported class file major version`, id a *Settings → Build Tools → Gradle → Gradle JDK* y elegid o descargad un JDK 21.
- En el móvil, las **opciones de desarrollador**: *Ajustes → Información del teléfono → tocar 7 veces «Número de compilación»*.

## Compilar e instalar, paso a paso

**1. Cerrar el proyecto en Android Studio** si estaba abierto desde `\\wsl.localhost` (*File → Close Project*).

**2. Compilar la web y pasarla a Android** (WSL):
```bash
cd ~/workspace/rodi_vision/front-end/mobile
npm run build && npx cap sync android
```

**3. Copiar el proyecto a Windows** (PowerShell):
```powershell
$src = "\\wsl.localhost\Ubuntu-22.04\home\<usuario>\workspace\rodi_vision\front-end\mobile"
$dst = "C:\dev\rodi-mobile"
robocopy "$src\android" "$dst\android" /MIR /XD .gradle build .idea /NFL /NDL /NJH
robocopy "$src\node_modules\@capacitor" "$dst\node_modules\@capacitor" /MIR /NFL /NDL /NJH
```
`/MIR` deja la copia igual que el original. `.gradle`, `build` y `.idea` no se copian, para no pisar las cachés de Windows.

> **No editéis nada en `C:\dev\rodi-mobile`.** Es solo una copia para compilar: el código de verdad está en WSL y `/MIR` borra lo que no esté en el original.

**4. Abrir la copia en Android Studio** (PowerShell):
```powershell
& "C:\Program Files\Android\Android Studio\bin\studio64.exe" "C:\dev\rodi-mobile\android"
```

**5. Esperar al *Gradle sync*.** Después, conectad el móvil (ver abajo), elegidlo en el desplegable de dispositivos y pulsad **▶**.

**Cada vez que cambiéis el código de la app:** repetid los pasos 2 y 3 y pulsad ▶ otra vez.

## Conectar el móvil al backend

Antes de nada, arrancad el backend en WSL:
```bash
cd ~/workspace/rodi_vision/front-end/backend
python3 -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```
✅ http://localhost:8000/api/status tiene que responder en el navegador del PC.

### Forma A · Por cable USB (recomendada)

1. En el móvil: *Opciones de desarrollador → **Depuración USB*** → activar.
2. Conectad un cable **de datos** (algunos solo cargan). En el aviso *¿Permitir depuración USB?*, marcad *Permitir siempre desde este ordenador* y pulsad **Permitir**.
3. Comprobad la conexión y redirigid el puerto (PowerShell):
   ```powershell
   $adb = "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe"
   & $adb devices                     # ✅ tiene que salir el móvil con la palabra "device"
   & $adb reverse tcp:8000 tcp:8000   # el localhost:8000 del móvil pasa a ser el localhost:8000 del PC
   ```
   - Si sale `unauthorized`, aceptad el aviso en el móvil.
   - Si no sale nada, cambiad de cable o de puerto USB.
4. ✅ Abrid http://localhost:8000/api/status en el Chrome del móvil: tiene que responder.
5. Instalad la app con ▶ (paso 5 de arriba).
6. En la app, **⚙︎ → Ajustes del servidor** → `http://localhost:8000`.

`adb reverse` se pierde cada vez que desconectáis el cable o se reinicia `adb`. Cuando pase, repetid el paso 3.

### Forma B · Por Wi-Fi

WSL en modo NAT no se ve desde la red, así que Windows tiene que reenviar el puerto.

1. Conectad el móvil y el PC a la **misma Wi-Fi**. Buscad la IP del PC con `ipconfig`, en *Adaptador de LAN inalámbrica Wi-Fi → Dirección IPv4*.
2. Reenviad el puerto 8000. En **PowerShell como administrador**, cambiando `<IP-PC>` por la IP del paso 1:
   ```powershell
   netsh interface portproxy add v4tov4 listenaddress=<IP-PC> listenport=8000 connectaddress=127.0.0.1 connectport=8000
   New-NetFirewallRule -DisplayName "Rodi backend 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Any
   ```
   Para comprobarlo: `netsh interface portproxy show all`.
3. ✅ Abrid `http://<IP-PC>:8000/api/status` en el Chrome del móvil.
   - Si no carga, probablemente esa Wi-Fi aísla los dispositivos entre sí (pasa en universidades y hackathons).
   - Usad el punto de acceso del móvil y repetid el paso 2 con la nueva IP.
   - O usad la forma A, o el túnel: `cloudflared tunnel --url http://localhost:8000`, y en la app poned la URL `https://…` que dé.
4. **Instalar sin cable** (Android 11 o más nuevo). En el móvil: *Opciones de desarrollador → **Depuración inalámbrica*** → *Vincular dispositivo con código de vinculación*. Después, en PowerShell:
   ```powershell
   & $adb pair <IP-movil>:<puerto-de-vinculación>    # pide el código de 6 cifras
   & $adb connect <IP-movil>:<puerto-principal>      # el de la pantalla principal de Depuración inalámbrica
   & $adb devices                                     # ✅ tiene que salir el móvil
   ```
   Si la app ya está instalada por cable, saltaos este paso.
5. En la app, **⚙︎ → Ajustes del servidor** → `http://<IP-PC>:8000`.

Si cambia la IP del PC, borrad la regla antigua y repetid los pasos 2 y 5:
```powershell
netsh interface portproxy delete v4tov4 listenaddress=<IP-PC-antigua> listenport=8000
```

### Emulador de Android
Poned `http://10.0.2.2:8000` en Ajustes del servidor. Dentro del emulador, `localhost` es el propio emulador.

## Resumen

| | Cable (A) | Wi-Fi (B) |
|---|---|---|
| URL en la app | `http://localhost:8000` | `http://<IP-PC>:8000` |
| Qué hay que repetir | `adb reverse` cada vez que se conecta el cable | `portproxy` y la URL cuando cambia la IP |
| Problemas típicos | cable que solo carga | Wi-Fi que aísla los dispositivos, firewall |
