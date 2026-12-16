# RocketStats — Rocket League Session Tracker Overlay (EAC-Safe)

Overlay minimalista, ultraligero y **100 % compatible con Easy Anti-Cheat (EAC)** para hacer seguimiento en tiempo real de tus sesiones competitivas de Rocket League en Windows (modo **Ventana sin bordes / Borderless**).

## Seguridad (100 % EAC-Safe)

- **Sin lectura ni inyección de memoria** en `RocketLeague.exe`.
- **Sin BakkesMod, sin hooks de DirectX y sin hooks de teclado de bajo nivel** (`SetWindowsHookEx` / librería `keyboard`).
- Ventana externa independiente de Windows siempre encima, transparente y *click-through* (`Qt.WindowTransparentForInput` + `WS_EX_TRANSPARENT`).
- Atajos globales mediante la API nativa de Windows **`RegisterHotKey`** (`ctypes` + `QAbstractNativeEventFilter`), sin requerir permisos de administrador.
- Fuentes de datos pasivas y oficiales: lectura incremental de `Launch.log` y cliente TCP local de la Stats API oficial (`TAStatsAPI.ini` en `127.0.0.1:49123`).

---

## Características (v1.0)

- **Seguimiento independiente por playlist:** Ranked 2v2 (`11`), Ranked 3v3 (`13`) y Ranked 1v1 (`10`), conservando el MMR inicial, MMR actual, delta neto, W/L, % de victoria, **partidos con MVP (`★`)** y racha activa por separado sin mezclar playlists.
- **Control de *Instant Leave* / Forfeit:** Si sales rápido antes de que llegue el nuevo MMR, el partido permanece en estado pendiente (`…`) y se concilia automáticamente con la siguiente actualización real de MMR de esa playlist (sin falsos `+0`).
- **Modo residente en reposo (0 % CPU sin juego) y activación automática:** Permanece dormido en la bandeja del sistema sin hilos de fondo, sin polling de disco, sin sockets ni atajos ocupados mientras Rocket League está cerrado. Al detectar que se abre Rocket League, arranca automáticamente los colectores, abre una **nueva sesión en modo compacto** y muestra el overlay; al cerrar RL, vuelve a modo reposo.
- **Restaurar última sesión (`F10`):** Si cerraste Rocket League sin querer o crasheó, puedes pulsar **`F10`** (o desde la bandeja) para recuperar la sesión anterior. En cuanto empiece el 1.er partido de la nueva sesión, la restauración queda bloqueada definitivamente.
- **Autoinicio silencioso con Windows:** Activación opcional desde la bandeja (*"Iniciar con Windows"*) o `--autostart on` usando `HKCU\...\Run` y `pythonw.exe` (sin ventana de consola ni permisos de administrador).
- **HUD minimalista con 2 modos:**
  - **Compacto (por defecto):** `[2v2] 1633 (+18)  •  5W - 3L  •  Racha: 3W` (más aviso `F10: restaurar` solo antes del 1.er partido si existe sesión previa).
  - **Expandido (`F8`):** Resumen de sesión (con contador de MVPs), selector de playlist, mini gráfica *sparkline* de MMR dibujada con `QPainter` y lista de los últimos partidos (`#1 | 2v2 | W | 3-1 | +9 ★ MVP`).
- **Posicionamiento libre (`F9`):** Desbloquea el overlay para arrastrarlo a cualquier esquina y guarda las coordenadas en `config.json`.
- **Auto-ocultado opcional:** Oculta el overlay durante el partido activo y lo vuelve a mostrar al terminar o en menús.
- **Persistencia local histórica:** Base de datos SQLite en `data/tracker.db` con tablas `sessions`, `session_playlists`, `matches` (incluyendo `is_mvp`) y `mmr_history` (evolución histórica de MMR a lo largo del tiempo).

---

## Instalación en PyCharm (Windows)

1. **Abre el proyecto en PyCharm** y asegúrate de tener seleccionado un intérprete de **Python 3.11+** (entorno virtual `.venv`).
2. **Instala las dependencias** desde la terminal de PyCharm:
   ```powershell
   pip install -r requirements.txt
   ```
3. **Prueba rápida sin abrir Rocket League (Modo Simulador GC2):**
   ```powershell
   python -m src.main --simulate --expanded
   ```
   Verás aparecer el overlay con una secuencia realista de partidos en 2v2 y 3v3 (~1600 MMR), incluyendo un caso de *instant leave* con conciliación diferida, actualizando la gráfica y `data/tracker.db`.
   - En PyCharm puedes crear una *Run Configuration* de Python apuntando a `src/main.py` (o `main.py`) con parámetros `--simulate --expanded` para probar al instante, y otra sin argumentos para jugar.

---

## Configuración de Rocket League (`TAStatsAPI.ini`)

Para detectar inicio/fin de partido, marcador y victoria/derrota en tiempo real mediante la Stats API oficial local:

### Opción automática (recomendada)
Ejecuta una sola vez:
```powershell
python -m src.main --setup-stats-api
```
Esto creará o verificará el archivo en:
```text
%USERPROFILE%\Documents\My Games\Rocket League\TAGame\Config\TAStatsAPI.ini
```
(Usa `--setup-stats-api --force` si ya existía y quieres sobrescribirlo.)

### Opción manual
Crea o edita `%USERPROFILE%\Documents\My Games\Rocket League\TAGame\Config\TAStatsAPI.ini` asegurándote de que `PacketSendRate` sea mayor que `0` (por defecto Rocket League trae `PacketSendRate=0`, que desactiva la API):
```ini
[TAGame.MatchStatsExporter_TA]
Port=49123
WebPort=49124
PacketSendRate=5
```
Reinicia Rocket League tras guardar el archivo. El cliente de RocketStats se reconectará automáticamente aunque abras el overlay antes o después del juego.

---

## Verificación de formato de `Launch.log` (`--debug-log`)

Si un parche futuro de Rocket League cambia el formato de las líneas de skill/MMR en `Launch.log`, ejecuta:
```powershell
python -m src.main --debug-log
```
Las líneas relacionadas con `skill`, `mmr`, `mu`, `playlist` y `matchmaking` se mostrarán en la consola con el prefijo `[DEBUG-LOG]`. Todos los patrones Regex están aislados en `src/collectors/log_patterns.py` para ajustarlos fácilmente.

---

## Recomendación para Windows 11 (Baja latencia en Borderless)

Para que el overlay sea visible sobre el juego con la mínima latencia de entrada posible:

1. En **Rocket League → Ajustes → Vídeo**, configura el modo de pantalla en **Sin bordes (Borderless)**.
2. En **Windows 11**, abre **Configuración → Sistema → Pantalla → Gráficos → Cambiar la configuración de gráficos predeterminada** y activa:
   - **Optimizaciones para juegos en ventana** (*Optimizations for windowed games*).
   - **Frecuencia de actualización variable (VRR)** si tu monitor es compatible.

Esto habilita el *flip model* moderno de DXGI en Windows 11, logrando una latencia prácticamente idéntica a Pantalla Completa Exclusiva mientras mantienes overlays externos EAC-safe totalmente visibles.

---

## Atajos y Controles

| Atajo / Acción | Función |
|---|---|
| **`F8`** | Expandir / Contraer gráfica de MMR e historial de partidos *(activo solo mientras RL está abierto)* |
| **`F9`** | Desbloquear / Bloquear posición (arrastra para mover y guarda en `config.json`) |
| **`F10`** | Restaurar última sesión (disponible solo antes de que empiece el 1.er partido de la nueva sesión) |
| **Icono en bandeja del sistema** | Estado (Activo / En reposo), Expandir/Contraer, Bloquear/Mover, Auto-ocultar en partido, Iniciar con Windows, Playlist activa, Restaurar última sesión (`F10`), Nueva sesión y Salir |

> **Nota sobre MVP:** Si la Stats API no incluye el campo `IsLocal` en los datos de jugadores de tu parche, puedes guardar tu nombre visible de Rocket League una vez para usarlo como respaldo en el cálculo de MVP:
> ```powershell
> .\.venv\Scripts\python.exe -m src.main --player-name "TuNombreEnRL"
> ```
> Y para activar el inicio automático silencioso con Windows desde consola (o desde el menú de bandeja):
> ```powershell
> .\.venv\Scripts\python.exe -m src.main --autostart on
> ```

---

## Ejecutar Tests

```powershell
pytest -v
```

---

## Instalación portátil y actualizaciones (`RocketStatsInstaller.exe`)

RocketStats es **100 % portátil**: todos los archivos del programa y los datos personales (`config.json`, `data/tracker.db`, `logs/`) viven **dentro de la carpeta que elija cada usuario**. No instala nada fuera de esa carpeta.

```text
<CarpetaElegida>/
├── RocketStats.exe      ← Lanzador ligero (sin consola, con icono)
├── src/                 ← Código Python editable
├── _internal/           ← Runtime embebido (Python + PySide6, sin instalar Python)
├── version.json         ← Versión instalada para el actualizador
├── config.json          ← Creado en el 1.er arranque (NUNCA tocado por el updater)
├── data/tracker.db      ← Base de datos propia de cada usuario (NUNCA tocada)
└── logs/rocketstats.log ← Logs propios de diagnóstico (NUNCA tocados)
```

### Para tus amigos (0 pasos de terminal, sin bajar ZIPs manualmente)
1. Descargan únicamente **`RocketStatsInstaller.exe`** desde la sección **Releases** de GitHub.
2. Lo abren, eligen su carpeta (p. ej. `Documentos\RocketStats`) y pulsan **Instalar ahora**.
   - *(La primera vez Windows SmartScreen puede pedir "Más información → Ejecutar de todas formas".)*
3. Cuando saques una nueva versión, vuelven a abrir **`RocketStatsInstaller.exe`** apuntando a su misma carpeta y pulsan **Actualizar ahora**:
   - Si solo cambiaste código en `src/`, descarga únicamente **`RocketStats-src.zip`** (~50 KB, tarda 1 segundo).
   - **Nunca descarga ni toca `data/`, `logs/` ni `config.json`.**

### Para ti: compilar y publicar una nueva versión en GitHub
- **Compilar todo (app + ZIPs + `RocketStatsInstaller.exe`):**
  ```powershell
  .\.venv\Scripts\python.exe build_exe.py
  ```
- **Publicar una nueva Release en GitHub en 1 comando** (sube `RocketStatsInstaller.exe`, `RocketStats.zip` y `RocketStats-src.zip`):
  ```powershell
  .\.venv\Scripts\python.exe publish_release.py v1.0.0 --notes "Primera versión portátil"
  ```
- **Para actualizaciones rápidas solo de código en `src/` (sin recompilar los `.exe`):**
  ```powershell
  .\.venv\Scripts\python.exe publish_release.py v1.0.1 --update-only --notes "Mejoras en overlay"
  ```

> **Importante sobre visibilidad de GitHub:** Para que tus amigos puedan descargar desde `RocketStatsInstaller.exe` sin introducir ningún token de GitHub, el repositorio debe ser **Público** (o usar un repositorio público de Releases). Si el repositorio es privado, el instalador permite pegar un token de GitHub opcionalmente.

