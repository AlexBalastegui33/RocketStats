# RocketStats (`v0.3`) — Rocket League Session Tracker Overlay (EAC-Safe)

Overlay minimalista, ultraligero, **100 % portátil** y **100 % compatible con Easy Anti-Cheat (EAC)** para hacer seguimiento en tiempo real de tu MMR, racha, historial de partidos y MVPs en sesiones competitivas de Rocket League en Windows.

---

## Tutorial de instalación (Windows — 100 % portátil)

No necesitas instalar Python ni usar la terminal. Todos los archivos del programa y tus datos personales viven dentro de la carpeta que elijas.

### 1. Descarga el instalador
Descarga **`RocketStatsInstaller.exe`** desde la última Release de GitHub:
- **[Descargar RocketStatsInstaller.exe (v0.3)](https://github.com/AlexBalastegui33/RocketStats/releases/latest/download/RocketStatsInstaller.exe)** *(o desde la pestaña [Releases](https://github.com/AlexBalastegui33/RocketStats/releases))*.

### 2. Instala en una carpeta portátil
1. Ejecuta **`RocketStatsInstaller.exe`**.
   - *Nota de Windows SmartScreen:* Al ser una app independiente sin firma comercial, Windows puede mostrar *"Windows protegió su PC"*. Pulsa **Más información → Ejecutar de todas formas**.
2. Elige la carpeta donde quieras guardar el programa (por ejemplo `Documentos\RocketStats` o `Escritorio\RocketStats`).
3. Pulsa **Instalar ahora**. El instalador descargará los archivos necesarios y creará la carpeta portátil.
4. Al terminar, marca **Abrir RocketStats ahora** (o abre `RocketStats.exe` dentro de esa carpeta).

> **Estructura portátil:**
> ```text
> <TuCarpeta>/
> ├── RocketStats.exe      ← Ejecutable principal (sin consola)
> ├── src/                 ← Código Python editable
> ├── assets/ranks/        ← Iconos de rangos y tabla de MMR (`thresholds.json`)
> ├── _internal/           ← Runtime embebido (Python + PySide6)
> ├── version.json         ← Versión instalada (v0.3)
> ├── config.json          ← Se crea en el 1.er arranque (tu configuración)
> ├── data/tracker.db      ← Se crea en el 1.er arranque (tu base de datos de MMR)
> └── logs/rocketstats.log ← Se crea en el 1.er arranque (logs de diagnóstico)
> ```

### 3. Configuración inicial (1.er arranque)
La primera vez que abras `RocketStats.exe`, aparecerá una ventana rápida de configuración inicial con 2 casillas:
1. **Activar Stats API de Rocket League (`TAStatsAPI.ini`)** — *Déjala marcada.* Configura automáticamente el archivo oficial de Rocket League para detectar inicio/fin de partido, marcador y MVP.
2. **Iniciar RocketStats con Windows** — *Opcional (recomendada).* Arranca en modo dormido en la bandeja del sistema (~0 % CPU) y aparece automáticamente al abrir Rocket League.

Pulsa **Guardar y empezar**.
- **No necesitas escribir tu nombre de usuario:** RocketStats detecta tu nick automáticamente la primera vez que abras Rocket League.
- Si ya tenías Rocket League abierto durante la instalación, **ciérralo y vuelve a abrirlo una vez** para que cargue `TAStatsAPI.ini` y detecte tu usuario.

### 4. Configura Rocket League en Sin bordes (Borderless)
Al ser un overlay externo **100 % EAC-Safe** (sin inyectar DirectX en el juego), necesita que Rocket League esté en modo ventana sin bordes para poder mostrarse por encima:
1. En **Rocket League → Ajustes → Vídeo**, selecciona **Sin bordes (Borderless)**.
2. *(Recomendado en Windows 11)* Abre **Configuración → Sistema → Pantalla → Gráficos → Cambiar la configuración de gráficos predeterminada** y activa:
   - **Optimizaciones para juegos en ventana** (*Optimizations for windowed games*).
   - **Frecuencia de actualización variable (VRR)** si tu monitor es compatible.

Esto habilita el *flip model* moderno de DXGI en Windows 11, logrando una latencia prácticamente idéntica a Pantalla Completa Exclusiva mientras mantienes overlays externos EAC-Safe visibles.

### 5. Cómo actualizar en el futuro (sin perder tus datos)
- **Comprobar desde la app:** Haz clic derecho en el icono de **RocketStats** en la bandeja del sistema (junto al reloj de Windows) → **Configuración → Comprobar actualizaciones...**.
- **Actualizar:** Abre **`RocketStatsInstaller.exe`** apuntando a tu misma carpeta y pulsa **Actualizar ahora**.
  - Si la actualización solo trae mejoras de código (`src/`), descarga únicamente **`RocketStats-src.zip`** (~70 KB, tarda 1 segundo).
  - **Tus datos están siempre a salvo:** el instalador/actualizador **nunca descarga ni modifica `data/tracker.db`, `logs/` ni `config.json`**.

---

## Seguridad (100 % EAC-Safe)

- **Sin lectura ni inyección de memoria** en `RocketLeague.exe`.
- **Sin BakkesMod, sin hooks de DirectX y sin hooks de teclado de bajo nivel** (`SetWindowsHookEx` / librería `keyboard`).
- Ventana externa independiente de Windows siempre encima, transparente y *click-through* (`Qt.WindowTransparentForInput` + `WS_EX_TRANSPARENT`).
- Atajos globales mediante la API nativa de Windows **`RegisterHotKey`** (`ctypes` + `QAbstractNativeEventFilter`), sin requerir permisos de administrador.
- Fuentes de datos pasivas y oficiales: lectura incremental de `Launch.log`, cliente TCP local de la Stats API oficial (`TAStatsAPI.ini` en `127.0.0.1:49123`) y confirmación opcional ligera por OCR nativo de Windows (`Windows.Media.Ocr`) **únicamente en el marcador post-partido** (nunca en menús).

---

## Características (`v0.3`)

- **Overlay vertical de Rango y División (estilo RankViewer):** Muestra tu MMR actual, rango/división, barra de progreso vertical y exactamente cuántos puntos te faltan para subir (`+X`) o bajar (`-X`) de división con los 23 iconos oficiales de Rocket League y tablas reales de Rocket League Tracker (`assets/ranks/thresholds.json`).
  - Redimensionado independiente estilo Word en **`F9`** (bordes laterales para escala de iconos/texto, bordes superior/inferior para longitud de barra y esquinas para ambos) con ajuste magnético al ras del borde de pantalla (0 px).
  - Visibilidad inteligente configurable desde **`F9`** (**Buscando**, **Fin** de partida o **Siempre**), ocultándose automáticamente al instante al volver al menú principal (`MatchDestroyed` vía Stats API + respaldo en `Launch.log`).
  - Botón de ojo en **`F9`** para ocultar/mostrar individualmente cada overlay (MMR y Rango).
- **Integración con Bridge privado de MMR (`server-go`):** Consulta tu MMR real al abrir Rocket League (para mostrar el último modo jugado desde el primer segundo) y como respaldo tras cada partida si `Launch.log`/OCR no lo confirman. Incluye lista blanca editable en caliente (`allowed_players.txt`) en el servidor Go y pie de depuración opcional en `F8` (**Bandeja → Configuración → Modo Debug**).
- **Seguimiento independiente por playlist:** Ranked 2v2 (`11`), Ranked 3v3 (`13`) y Ranked 1v1 (`10`), conservando MMR inicial, MMR actual, delta neto, W/L, % de victoria, **partidos con MVP (`★`)** y racha activa por separado sin mezclar playlists.
- **MMR estimado al instante (`≈`) + confirmación exacta:** Al acabar cada partido muestra al momento el MMR estimado (`≈+9` / `≈-9`) y lo sustituye automáticamente por el MMR exacto en cuanto llega la confirmación del marcador post-partido (OCR ligero opcional) o de `Launch.log` al volver a buscar cola (incluso tras *Instant Leave* / Forfeit, sin falsos `+0`).
- **Detección automática de usuario:** Identifica tu nombre visible de Rocket League al iniciar el juego sin configuración manual.
- **Modo residente en reposo (~0 % CPU sin juego):** Permanece dormido en la bandeja del sistema sin hilos de fondo, sin polling de disco, sin sockets ni atajos ocupados mientras Rocket League está cerrado. Al abrir Rocket League, arranca automáticamente una **nueva sesión en modo compacto** y muestra el overlay; al cerrar el juego, vuelve a reposo.
- **Restaurar última sesión (`F10`):** Si cerraste Rocket League sin querer o crasheó, puedes pulsar **`F10`** (o desde la bandeja) para recuperar la sesión anterior. En cuanto empiece el 1.er partido de la nueva sesión, la restauración queda bloqueada definitivamente.
- **HUD minimalista con 2 modos:**
  - **Compacto (por defecto):** `[2v2] 1633 (+18)  •  5W - 3L  •  Racha: 3W` (más aviso `F10: restaurar` solo antes del 1.er partido si existe sesión previa).
  - **Expandido (`F8`):** Resumen de sesión (con contador de MVPs), selector de playlist, mini gráfica *sparkline* de MMR dibujada con `QPainter` (tramos verdes en victorias, rojos en derrotas y discontinua ámbar si está pendiente) y lista de los últimos partidos (`#1 | 2v2 | W | 3-1 | +9 ★ MVP`).
- **Posicionamiento y escalado libre (`F9`):** Desbloquea el overlay para moverlo y escalarlo (65 %–200 % con tirador en esquina, rueda del ratón o botones `− / 100% / +` debajo del overlay sin ensancharlo) guardando posición y tamaño en `config.json`.
- **Auto-ocultado opcional:** Oculta el overlay durante el partido activo y lo vuelve a mostrar al terminar o en menús.
- **Persistencia local histórica:** Base de datos SQLite en `data/tracker.db` con tablas `sessions`, `session_playlists`, `matches` (incluyendo `is_mvp`) y `mmr_history`.

---

## Atajos y Controles

| Atajo / Acción | Función |
|---|---|
| **`F8`** | Expandir / Contraer gráfica de MMR e historial de partidos *(activo mientras RL está abierto)* |
| **`F9`** | Desbloquear / Bloquear posición y tamaño (arrastra para mover, rueda o esquina para escalar y guarda en `config.json`) |
| **`F10`** | Restaurar última sesión (disponible solo antes de que empiece el 1.er partido de la nueva sesión) |
| **Icono en bandeja del sistema** | Estado (Activo / En reposo), Expandir/Contraer, Bloquear posición y tamaño, Auto-ocultar en partido, Iniciar con Windows, Playlist activa, Restaurar última sesión (`F10`), Nueva sesión, **Configuración** (*Activar Stats API*, *Confirmar MMR en marcador (OCR)*, *Comprobar actualizaciones...*, *Abrir carpeta de datos*, *Abrir archivo de logs*) y Salir |

---

## Configuración manual de `TAStatsAPI.ini` (solo si la necesitas)

El asistente inicial (o clic derecho en bandeja → **Configuración → Activar Stats API de Rocket League**) ya hace esto por ti automáticamente. Si prefieres revisarlo manualmente, el archivo está en:

```text
%USERPROFILE%\Documents\My Games\Rocket League\TAGame\Config\TAStatsAPI.ini
```

Debe tener `PacketSendRate` mayor que `0` (por defecto Rocket League trae `PacketSendRate=0`, que desactiva la API):

```ini
[TAGame.MatchStatsExporter_TA]
Port=49123
WebPort=49124
PacketSendRate=5
```

Reinicia Rocket League tras guardar el archivo.

---

## Desarrollo (PyCharm / Código fuente)

### Instalación en PyCharm (Windows)
1. Abre el proyecto en PyCharm con un intérprete de **Python 3.11+** (entorno virtual `.venv`).
2. Instala las dependencias:
   ```powershell
   pip install -r requirements.txt
   ```
3. **Prueba rápida sin abrir Rocket League (Modo Simulador GC2):**
   ```powershell
   python -m src.main --simulate --expanded
   ```
   Verás aparecer el overlay con una secuencia realista de partidos en 2v2 y 3v3 (~1600 MMR), incluyendo un caso de *instant leave* con conciliación diferida, actualizando la gráfica y `data/tracker.db`.
4. **Configurar Stats API o depurar `Launch.log` desde consola:**
   ```powershell
   python -m src.main --setup-stats-api
   python -m src.main --debug-log
   ```
   Los patrones Regex de `Launch.log` están aislados en `src/collectors/log_patterns.py`.

### Ejecutar Tests
```powershell
pytest -v
```

### Compilar y publicar una nueva Release en GitHub
- **Compilar todo (app + `RocketStats.zip` + `RocketStats-src.zip` + `RocketStatsInstaller.exe`):**
  ```powershell
  .\.venv\Scripts\python.exe build_exe.py --version v0.3
  ```
- **Publicar una nueva Release completa en GitHub en 1 comando:**
  ```powershell
  .\.venv\Scripts\python.exe publish_release.py v0.3 --notes "Mejoras y correcciones"
  ```
- **Publicar una actualización rápida solo de código en `src/` (sin recompilar los `.exe`):**
  ```powershell
  .\.venv\Scripts\python.exe publish_release.py v0.3 --update-only --notes "Mejoras en overlay"
  ```
