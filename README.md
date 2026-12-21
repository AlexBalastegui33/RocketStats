# RocketStats (`v0.5.3`) — Rocket League Overlays & Desktop Analytics (EAC-Safe)

Suite minimalista, ultraligera, **100 % portátil** y **100 % compatible con Easy Anti-Cheat (EAC)** para Windows que combina **3 overlays en tiempo real**, una **aplicación desktop de analítica histórica** y un **bridge privado de MMR en Go (`server-go/`)** para hacer seguimiento completo de tu MMR, rangos, sesiones, partidos y rivales/compañeros en Rocket League.

---

## Tutorial de instalación (Windows — 100 % portátil)

No necesitas instalar Python ni usar la terminal. Todos los archivos del programa y tus datos personales viven dentro de la carpeta portátil que elijas.

### 1. Descarga el instalador
Descarga **`RocketStatsInstaller.exe`** desde la última Release de GitHub:
- **[Descargar RocketStatsInstaller.exe (v0.5.3)](https://github.com/AlexBalastegui33/RocketStats/releases/latest/download/RocketStatsInstaller.exe)** *(o desde la pestaña [Releases](https://github.com/AlexBalastegui33/RocketStats/releases))*.

### 2. Instala en una carpeta portátil
1. Ejecuta **`RocketStatsInstaller.exe`**.
   - *Nota de Windows SmartScreen:* Al ser una aplicación independiente sin firma comercial de código, Windows puede mostrar *"Windows protegió su PC"*. Pulsa **Más información → Ejecutar de todas formas**.
2. Elige la carpeta base donde quieras instalarlo (por ejemplo `Documentos` o `Escritorio`):
   - El instalador creará automáticamente una subcarpeta **`RocketStats\`** dentro de la ubicación elegida (salvo que la carpeta seleccionada ya se llame `RocketStats`, en cuyo caso instala/actualiza directamente ahí).
3. Pulsa **Instalar ahora**. El instalador descargará el paquete portátil, creará el acceso directo en el **Menú Inicio de Windows** (para encontrar **`RocketStats`** al pulsar la tecla de Windows) y preparará todo automáticamente.
4. Al terminar, marca **Abrir RocketStats ahora** (o ejecuta `RocketStats.exe` dentro de esa carpeta).

> **Estructura portátil:**
> ```text
> <TuCarpeta>/RocketStats/
> ├── RocketStats.exe      ← Ejecutable principal (sin consola)
> ├── src/                 ← Código Python editable (actualizable en ~1 s)
> ├── assets/ranks/        ← 23 iconos oficiales de rangos y tabla de MMR (`thresholds.json`)
> ├── _internal/           ← Runtime embebido (Python + PySide6)
> ├── version.json         ← Versión instalada (`v0.5.3`)
> ├── config.json          ← Se crea en el 1.er arranque (tu configuración y posiciones)
> ├── data/tracker.db      ← Se crea en el 1.er arranque (tu histórico SQLite de MMR, partidos y H2H)
> ├── data/match_telemetry.db ← Se crea al jugar (tus estadísticas propias, goles y eventos de partido)
> └── logs/rocketstats.log ← Se crea en el 1.er arranque (logs de diagnóstico)
> ```

### 3. Configuración inicial (1.er arranque)
La primera vez que abras `RocketStats.exe`, aparecerá un asistente rápido con 2 opciones:
1. **Activar Stats API de Rocket League (`TAStatsAPI.ini`)** — *Déjala marcada.* Configura automáticamente el archivo oficial de Rocket League para detectar inicio/fin de partido, marcador, MVP, lobby y kickoff.
2. **Iniciar RocketStats con Windows** — *Opcional (recomendada).* Arranca dormido en la bandeja del sistema (~0 % CPU) y se activa automáticamente al abrir Rocket League.

Pulsa **Guardar y empezar**.
- **Detección automática:** No necesitas escribir tu nombre de usuario ni tu Steam/Epic ID; RocketStats los detecta automáticamente desde `Launch.log` al abrir Rocket League.
- Si ya tenías Rocket League abierto durante la instalación, **ciérralo y vuelve a abrirlo una vez** para que cargue `TAStatsAPI.ini`.

### 4. Configura Rocket League en Sin bordes (Borderless)
Al ser un conjunto de overlays externos **100 % EAC-Safe** (sin inyectar DirectX en el juego), necesita que Rocket League esté en modo ventana sin bordes:
1. En **Rocket League → Ajustes → Vídeo**, selecciona **Sin bordes (Borderless)**.
2. *(Recomendado en Windows 11)* Abre **Configuración → Sistema → Pantalla → Gráficos → Cambiar la configuración de gráficos predeterminada** y activa:
   - **Optimizaciones para juegos en ventana** (*Optimizations for windowed games*).
   - **Frecuencia de actualización variable (VRR)** si tu monitor es compatible.

Esto habilita el *flip model* moderno de DXGI en Windows 11, manteniendo una latencia prácticamente idéntica a Pantalla Completa Exclusiva mientras los overlays externos permanecen visibles.

### 5. Actualizaciones automáticas (sin perder tus datos)
- **Aviso automático al iniciar:** Al abrir RocketStats, comprueba en segundo plano si existe una nueva versión en GitHub Releases y te pregunta si quieres actualizar directamente.
- **Actualización directa (`--auto-update`):** Si aceptas (o pulsas **Bandeja → Configuración → Comprobar actualizaciones...**), lanza `RocketStatsInstaller.exe` automáticamente sobre tu carpeta actual sin volver a pedir ubicación.
- **Descarga ultrarrápida y segura:** Cuando solo cambia código en `src/`, descarga únicamente **`RocketStats-src.zip`** (~500 KB, tarda unos segundos) y **nunca toca `data/tracker.db`, `logs/` ni `config.json`**.

---

## Características (`v0.5.3`)

### 1. Tres overlays independientes (EAC-Safe y Z-order inteligente)
Todos los overlays comparten **control de Z-order inteligente**: se mantienen siempre por encima de Rocket League mientras juegas, pero **nunca tapan otras aplicaciones** (navegador, Discord, etc.) si cambias de ventana o haces Alt+Tab, y se ocultan al minimizar el juego.

- **Overlay de Sesión y MMR (`src/ui/overlay_window.py`)**:
  - **Modo compacto (por defecto):** `[2v2] 1388 (+18)  •  5W - 3L  •  Racha: 3W` (más aviso `F10: restaurar` antes del 1.er partido si hay sesión anterior recuperable).
  - **Modo expandido (`F8`):** Resumen de sesión con MVPs (`★`), botón **`↻ Sincronizar MMR`** para actualizar manualmente desde PsyNet, gráfica *sparkline* ampliada con tintado sutil por rango y margen vertical hacia la división superior e inferior, historial reciente de partidos y pie opcional de depuración (**Bandeja → Configuración → Modo Debug**).
  - **Seguimiento preciso y tolerante a abandonos:**
    - MMR estimado al instante (`≈`) tras acabar un partido, reemplazado automáticamente por el MMR exacto al llegar la confirmación de `Launch.log`, el bridge de PsyNet o el OCR opcional del marcador.
    - Detecta derrotas por abandono / *rage quit* (`MatchDestroyed`), reintenta automáticamente contra el bridge cada **2 minutos** si un partido queda pendiente y reparte de forma realista lotes mixtos (`W + L`) manteniendo la suma exacta de MMR.
- **Overlay vertical de Rango y División (`src/ui/rank_viewer_window.py`)**:
  - Muestra MMR actual, rango/división, barra vertical de progreso y puntos exactos para subir (`+X`) o bajar (`-X`) usando los 23 iconos oficiales y las tablas de Rocket League Tracker (`assets/ranks/thresholds.json`).
  - Redimensionado independiente estilo Word en **`F9`** (ancho para escala de iconos/fuente, alto para longitud de la barra, esquinas para ambos) con ajuste al ras del borde de pantalla (0 px).
  - Reglas de visibilidad configurables desde **`F9`**: **Buscando**, **Fin** de partida o **Siempre**, con **fade-in/fade-out rápido** (160 ms / 200 ms) al aparecer o salir al menú principal.
- **Overlay de Rivales y Compañeros / Recent Players (`src/ui/lobby_history_window.py`)**:
  - Aparece al comenzar cada partido separado en **TU EQUIPO** (oculto en 1v1) y **RIVALES**.
  - Muestra exclusivamente el historial relevante al rol actual de cada jugador (`Nx · W-L (%)` y último marcador, o `Nuevo` si es la primera vez).
  - Desaparece automáticamente con un **fade-out rápido (200 ms)** al terminar la cuenta atrás hacia el kickoff, y también puede mostrarse en mitad del partido **manteniendo pulsado un botón configurable** (teclado o mando, tiempo mínimo visible de 0,3 s con fade-in/fade-out).
  - Configurable desde **`F9`** (posición, escala, botón del ojo y *"Solo si conozco a alguien del lobby"*) y desde la pestaña **Configuración** de la app desktop.
- **Control total en `F9`:** Desbloquea los 3 overlays a la vez para moverlos, escalarlos y activar/ocultar cada uno individualmente con el **botón del ojo**.

### 2. Aplicación Desktop de Estadísticas (`src/ui/dashboard_window.py`)
Accesible desde la bandeja del sistema (**Abrir panel de estadísticas**) o ejecutando `RocketStats.exe --dashboard`, con diseño minimalista oscuro, insignia sutil de versión junto al título y **menú lateral desplegable (`☰`)** extensible para herramientas:

- **Resumen y MMR**:
  - Tarjeta principal con último MMR registrado, icono de rango, barra de progreso hacia la siguiente división, máximo histórico y winrate acumulado.
  - Tarjetas resumen del cambio de MMR en **Último día (24 h)**, **Última semana (7 días)** y **Último mes (30 días)**.
  - **Gráfica histórica interactiva de MMR por rango** con franjas suaves acordes al color de cada rango, líneas discontinuas de división, filtro temporal (`7D`, `30D`, `90D`, `Todo`) y tarjeta flotante oscura al pasar el ratón.
  - **Calendario mensual interactivo** de tamaño fijo (con delta neto por día y clic para filtrar) junto al historial completo de partidos.
- **Rivales y Compañeros (H2H)**:
  - Resumen de jugadores registrados, jugador más frecuente, rival más repetido y compañero más repetido.
  - Buscador (por nickname actual, nicknames anteriores o ID) y filtros por rol (**Todos / Rivales / Compañeros**) y modo (**Todas / 2v2 / 3v3 / 1v1**).
  - Tabla ordenada por número de veces cruzado con columnas **H2H Rival** y **H2H Comp.**.
  - Panel derecho de detalle con el nombre actual, nicknames previos, récords H2H separados (**Como rival** y **Como compañero**) e historial cronológico de partidos contra/con ese jugador.
- **Configuración**:
  - Apartado extensible en la parte inferior del menú lateral para ajustar controles y preferencias (actualmente el botón para mostrar el overlay de rivales y compañeros al mantenerlo pulsado, compatible con teclado, ratón y mandos de Xbox/PlayStation).

### 3. Persistencia local SQLite (`data/tracker.db` y `data/match_telemetry.db`)
Toda tu información se guarda localmente en SQLite (protegida automáticamente dentro de `data/`):
- `data/tracker.db`: tablas `sessions`, `session_playlists`, `matches` (incluyendo `is_mvp` y `match_guid`), `mmr_history`, `players` (actualizando siempre `last_nickname` y guardando `previous_nicknames`) y `player_encounters` (relación `teammate`/`opponent`, playlist, resultado `W`/`L` y marcador).
- `data/match_telemetry.db`: base de datos independiente enlazada por `match_guid` que guarda **únicamente tus estadísticas propias** por partido (`match_details`: mapa, prórroga, duración, `score`, `goals`, `assists`, `saves`, `shots`, `demos`, `touches`, `car_touches` y `loadout_json`; `match_goals`: línea temporal de goles; y `match_events`: eventos personales de `TAStatsAPI`).

### 4. Modo residente en reposo y sesiones inteligentes
- **~0 % CPU sin juego:** Mientras Rocket League está cerrado permanece en la bandeja del sistema sin hilos de captura, sin polling de disco ni atajos globales ocupados.
- **Sesión automática + Restaurar (`F10`):** Al abrir Rocket League abre una sesión nueva en modo compacto y consulta tu MMR inicial; si cerraste el juego por error, puedes pulsar **`F10`** antes del 1.er partido para restaurar la sesión anterior.

### 5. Bridge privado de MMR en Go (`server-go/`)
Microservicio HTTP ligero y desacoplado escrito en Go puro (`CGO_ENABLED=0`, pensado para Oracle Cloud ARM64 detrás de Caddy con HTTPS) para consultar el MMR real en PsyNet mediante una única cuenta secundaria:
- Cola secuencial estricta (1 worker, sin ráfagas, intervalo mínimo configurable), caché corta en memoria con TTL, circuit breaker ante rate limits y lista blanca de jugadores (`allowed_players.txt`) recargable en caliente.
- **Auto-actualización ante parches de Rocket League:** si PsyNet devuelve `VersionMismatch`, consulta automáticamente `dank/rlapi` en GitHub para actualizar la versión/FeatureSet y reintenta cada 2 horas hasta resolverse.
- Consulta la guía completa en [`server-go/README.md`](server-go/README.md).

---

## Seguridad (100 % EAC-Safe)

- **Sin lectura ni inyección de memoria** en `RocketLeague.exe`.
- **Sin BakkesMod, sin hooks de DirectX y sin hooks de teclado de bajo nivel** (`SetWindowsHookEx` / librería `keyboard`).
- Ventanas independientes de Windows transparentes y *click-through* (`Qt.WindowTransparentForInput` + `WS_EX_TRANSPARENT`).
- Atajos globales mediante la API nativa **`RegisterHotKey`** (`ctypes` + `QAbstractNativeEventFilter`), sin permisos de administrador.
- Fuentes de datos pasivas y oficiales: lectura incremental de `Launch.log`, cliente TCP local de la Stats API oficial (`TAStatsAPI.ini` en `127.0.0.1:49123`), consultas puntuales al bridge HTTPS propio y OCR nativo opcional (`Windows.Media.Ocr`) únicamente sobre el marcador post-partido.

---

## Atajos y Controles

| Atajo / Acción | Función |
|---|---|
| **`F8`** | Expandir / Contraer overlay de sesión (gráfica de MMR e historial reciente) *(activo con RL abierto)* |
| **`F9`** | Desbloquear / Bloquear los 3 overlays para mover, escalar, alternar visibilidad (ojo) y configurar reglas |
| **`F10`** | Restaurar la última sesión (disponible solo antes de empezar el 1.er partido de la sesión actual) |
| **Icono en bandeja del sistema** | **Abrir panel de estadísticas (App Desktop)**, estado (Activo / En reposo), controles de overlay, Auto-ocultar en partido, Iniciar con Windows, Playlist activa, Restaurar sesión (`F10`), Nueva sesión, **Configuración** (*Bridge MMR*, *Activar Stats API*, *Confirmar MMR por OCR*, *Modo Debug*, *Comprobar actualizaciones...*, *Abrir carpeta de datos*, *Abrir logs*) y Salir |

---

## Configuración manual de `TAStatsAPI.ini` (solo si la necesitas)

El asistente inicial (o clic derecho en bandeja → **Configuración → Activar Stats API de Rocket League**) configura este archivo automáticamente. Su ubicación estándar es:

```text
%USERPROFILE%\Documents\My Games\Rocket League\TAGame\Config\TAStatsAPI.ini
```

Debe tener `PacketSendRate` mayor que `0` (por defecto Rocket League trae `0`, que desactiva la API):

```ini
[TAGame.MatchStatsExporter_TA]
Port=49123
WebPort=49124
PacketSendRate=5
```

Reinicia Rocket League tras guardar el archivo.

---

## Estructura del repositorio

```text
RocketStats/
├── src/
│   ├── main.py                        ← Controlador principal, ciclo reposo/activo y señales
│   ├── config.py                      ← Persistencia de config.json y TAStatsAPI.ini
│   ├── database.py                    ← SQLite (sesiones, partidos, MMR, jugadores y H2H)
│   ├── session_manager.py             ← Lógica de sesiones, estimación y conciliación de MMR
│   ├── dashboard_analytics.py         ← Cálculo de métricas históricas, calendario y bandas de rango
│   ├── rank_thresholds.py             ← Lectura de umbrales de rango/división e iconos
│   ├── collectors/                    ← Launch.log, TAStatsAPI, Bridge MMR, OCR post-partido y simulador
│   ├── system/                        ← Presencia de RL, Z-order, autostart, instancia única y updater
│   └── ui/                            ← Overlays (MMR, Rango, Lobby H2H), App Desktop, bandeja y diálogos
├── installer/                         ← Instalador/actualizador portátil con GUI (`RocketStatsInstaller.exe`)
├── server-go/                         ← Microservicio puente privado en Go hacia PsyNet (Linux ARM64)
├── tools/                             ← Utilidades auxiliares (`update_thresholds.py` para RL Tracker)
├── assets/ranks/                      ← 23 iconos de rango + `thresholds.json`
├── tests/                             ← Suite de tests unitarios y de UI (`pytest`)
├── build_exe.py                       ← Generador del bundle portátil, ZIPs y el instalador `.exe`
└── publish_release.py                 ← Publicación automatizada en GitHub Releases
```

---

## Desarrollo (PyCharm / Código fuente)

### Ejecución local en Windows
1. Abre el proyecto en PyCharm con **Python 3.11+** (entorno virtual `.venv`).
2. Instala las dependencias:
   ```powershell
   pip install -r requirements.txt
   ```
3. **Pruebas rápidas sin abrir Rocket League:**
   ```powershell
   # Simulador GC2 (~1600 MMR) con partidos, instant leave y MVP
   python -m src.main --simulate --expanded

   # Abrir directamente la app desktop de estadísticas
   python -m src.main --dashboard
   ```
4. **Utilidades de diagnóstico / configuración:**
   ```powershell
   python -m src.main --setup-stats-api
   python -m src.main --debug-log
   ```

### Ejecutar tests
```powershell
.\.venv\Scripts\pytest.exe -v
```

### Actualizar umbrales de rangos (`assets/ranks/thresholds.json`)
Si cambian los umbrales en una nueva temporada, puedes regenerar `assets/ranks/thresholds.json` con [`tools/update_thresholds.py`](tools/update_thresholds.py).

### Compilar y sincronizar `dist/RocketStats/`
- **Sincronizar cambios rápidos en `src/` + regenerar los ZIPs (sin recompilar los `.exe`):**
  ```powershell
  .\.venv\Scripts\python.exe build_exe.py --update-only
  ```
- **Compilación completa (`RocketStats.exe`, `RocketStatsInstaller.exe` y ZIPs):**
  ```powershell
  .\.venv\Scripts\python.exe build_exe.py
  ```
- **Recompilar únicamente el instalador (`RocketStatsInstaller.exe`):**
  ```powershell
  .\.venv\Scripts\python.exe build_exe.py --installer-only
  ```
