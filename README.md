# RocketStats (`v0.9.3`) — Rocket League Overlays & Desktop Analytics (EAC-Safe)

Suite minimalista, ultraligera, **100 % portátil** y **100 % compatible con Easy Anti-Cheat (EAC)** para Windows que combina **3 overlays en tiempo real**, una **aplicación desktop de analítica histórica, estadísticas personales y club**, y un **bridge privado de MMR en Go (`server-go/`)** para hacer seguimiento completo de tu MMR, rangos, sesiones, partidos, club y rivales/compañeros en Rocket League.

---

## Tutorial de instalación (Windows — 100 % portátil)

No necesitas instalar Python ni usar la terminal. Todos los archivos del programa y tus datos personales viven dentro de la carpeta portátil que elijas.

### 1. Descarga el instalador
Descarga **`RocketStatsInstaller.exe`** desde la última Release de GitHub:
- **[Descargar RocketStatsInstaller.exe (v0.9.3)](https://github.com/AlexBalastegui33/RocketStats/releases/latest/download/RocketStatsInstaller.exe)** *(o desde la pestaña [Releases](https://github.com/AlexBalastegui33/RocketStats/releases))*.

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
> ├── RocketStats.exe          ← Ejecutable principal (sin consola)
> ├── src/                     ← Código Python editable (actualizable en ~1 s)
> ├── assets/ranks/            ← 23 iconos oficiales de rangos y tabla de MMR (`thresholds.json`)
> ├── _internal/               ← Runtime embebido (Python + PySide6)
> ├── version.json             ← Versión instalada (`v0.9.3`)
> ├── config.json              ← Se crea en el 1.er arranque (tu configuración, club y posiciones)
> ├── data/tracker.db          ← Se crea en el 1.er arranque (tu histórico SQLite de MMR, partidos y H2H)
> ├── data/match_telemetry.db  ← Se crea al jugar (tus estadísticas personales, goles y eventos de partido)
> └── logs/rocketstats.log     ← Se crea en el 1.er arranque (logs de diagnóstico)
> ```

### 3. Configuración inicial (1.er arranque)
La primera vez que abras `RocketStats.exe`, aparecerá un asistente rápido con 2 opciones:
1. **Activar Stats API de Rocket League (`TAStatsAPI.ini`)** — *Déjala marcada.* Configura automáticamente el archivo oficial de Rocket League para detectar inicio/fin de partido, marcador, MVP, lobby, telemetría y kickoff.
2. **Iniciar RocketStats con Windows** — *Opcional (recomendada).* Arranca dormido en la bandeja del sistema (~0 % CPU) y se activa automáticamente al abrir Rocket League.

Pulsa **Guardar y empezar**.
- **Detección automática:** No necesitas escribir tu nombre de usuario ni tu Steam/Epic ID; RocketStats los detecta automáticamente desde `Launch.log` al abrir Rocket League.
- **Clave del servidor MMR (opcional):** si usas el servidor privado, pide tu clave personal a quien lo administra y pégala en **Configuración → Servidor MMR privado**. Sin ella todo lo demás funciona; solo deja de consultarse el MMR por esa vía.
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
- **Actualización directa (`--auto-update`):** Si aceptas (o pulsas **Configuración → Actualizaciones → Comprobar...** o desde la bandeja), lanza `RocketStatsInstaller.exe` automáticamente sobre tu carpeta actual sin volver a pedir ubicación.
- **Descarga ultrarrápida y segura:** Cuando solo cambia código en `src/`, descarga únicamente **`RocketStats-src.zip`** (~605 KB, tarda unos segundos) y **nunca toca `data/tracker.db`, `data/match_telemetry.db`, `logs/` ni `config.json`**.

---

## Características (`v0.9.3`)

### 1. Tres overlays independientes (EAC-Safe, Z-order inteligente y F9 unificado)
Todos los overlays comparten:
- **Z-order inteligente:** se mantienen siempre por encima de Rocket League mientras juegas, pero **nunca tapan otras aplicaciones** (navegador, Discord, etc.) si cambias de ventana o haces Alt+Tab, y se ocultan al minimizar el juego.
- **Menú F9 unificado y auto-volteable (`src/ui/overlay_controls.py`):** al pulsar **`F9`**, cada overlay conserva su **tamaño real exacto** (permitiendo pegarlo a 0 px de los 4 bordes de pantalla) con un panel externo más oscuro para mover, escalar, alternar visibilidad (botón del ojo) y ajustar sus reglas. Si al pegarlo al borde inferior el panel F9 se saliera de pantalla, **salta automáticamente al borde superior** sin mover el overlay.

- **Overlay de Sesión y MMR (`src/ui/overlay_window.py`)**:
  - **Modo compacto (por defecto):** `[2v2] 1388 (+18)  •  5W - 3L  •  Racha: 3W` (más aviso `F10: restaurar` antes del 1.er partido si hay sesión anterior recuperable).
  - **Modo expandido (`F8`):**
    - Resumen de sesión con MVPs (`★`) y botón **`↻ Sincronizar MMR`** para actualizar manualmente desde PsyNet.
    - **Mini-tarjeta de rango y división:** icono oficial de tu rango, nombre y división actual, MMR y barra horizontal redondeada con el margen exacto para bajar (`-X`) y subir (`+Y`).
    - Gráfica *sparkline* con tintado sutil por rango, líneas de división e historial reciente de partidos, más pie opcional de depuración (**Modo Debug**).
  - **Seguimiento preciso y tolerante a party/abandonos:**
    - Soporte completo para modos principales (**1v1**, **2v2**, **3v3**) y competitivos extra (**Hoops**, **Rumble**, **Dropshot**, **Snow Day**, **Heatseeker**, **4v4** y **Torneos**), filtrando automáticamente modos Casual/no competitivos.
    - **Detección automática de Party:** jugando en party el MMR se consulta exclusivamente vía **PsyNet Bridge** (evitando valores erróneos de `Launch.log`).
    - MMR estimado al instante (`≈`) tras acabar un partido, detección de abandonos (`MatchDestroyed`), reintento automático cada **2 minutos** y descarte limpio de **partidos cancelados** (sin suficientes jugadores) sin dejar rastro.
    - El OCR post-partido del marcador viene **desactivado por defecto** y solo se usa si lo activas explícitamente en **Configuración**.
- **Overlay vertical de Rango y División (`src/ui/rank_viewer_window.py`)**:
  - Muestra MMR actual, rango/división, barra vertical de progreso encajada a ras contra los biseles de las tarjetas superior e inferior (sin huecos ni sangrado) y puntos exactos para subir (`+X`) o bajar (`-X`) usando los 23 iconos oficiales y las tablas de Rocket League Tracker (`assets/ranks/thresholds.json`).
  - Redimensionado independiente estilo Word en **`F9`** (ancho para iconos/fuente, alto para longitud de la barra, esquinas para ambos) con ajuste magnético a los bordes de pantalla.
  - Reglas de visibilidad configurables desde **`F9`**: **Buscando**, **Fin** de partida (manteniéndose visible aunque pulses *"Jugar de nuevo"*) o **Siempre**, con **fade-in/fade-out rápido** (160 ms / 200 ms).
- **Overlay de Rivales y Compañeros / Recent Players (`src/ui/lobby_history_window.py`)**:
  - Aparece al comenzar cada partido separado en **TU EQUIPO** (oculto en 1v1) y **RIVALES**.
  - **Tema de Club automático:** si juegas un partido de club (todos tus compañeros pertenecen al club configurado), tu equipo muestra el **nombre del club** y adopta su **color principal**.
  - Muestra el historial relevante al rol actual (`Nx · W-L (%)`, último marcador) junto a **cuándo os cruzasteis por última vez** (`Hace 1–5 partidos` o `last seen: DD/MM/AAAA`), o `Nuevo` si es la primera vez.
  - Desaparece con fade-out (200 ms) al empezar el kickoff y puede consultarse durante el partido **manteniendo pulsado un botón configurable** (teclado, ratón o mando, mínimo 0,3 s visible).

### 2. Aplicación Desktop de Analítica (`src/ui/dashboard_window.py`)
Accesible desde la bandeja (**Abrir Estadísticas (App)**) o con `RocketStats.exe --dashboard`, optimizada con **carga perezosa y caché por pestaña** (~4–6 ms al cambiar de vista), **tablas instantáneas** y **scrolleo suave por píxel** (`src/ui/smooth_scroll.py`) en todos los listados:

- **Resumen y MMR**:
  - Tarjeta principal con último MMR, icono de rango, barra de progreso de división, máximo histórico y winrate; soporte de playlists principales y menú **Extras ▾**.
  - Tarjetas de balance en **Último día (24 h)**, **Última semana (7 días)** y **Último mes (30 días)**.
  - **Gráfica histórica interactiva de MMR por rango** (`7D`, `30D`, `90D`, `Todo`), **calendario mensual interactivo** con filtro por día e historial de partidos clicable para abrir el inspector.
- **Estadísticas (`src/ui/stats_page.py` & `src/stats_analytics.py`)**:
  - Filtros por playlist (**Todas / 1v1 / 2v2 / 3v3 / Extras ▾**) y ventana (**Últ. 10 / 25 / 50 / 7D / 30D / Todo**).
  - **Tarjetas KPI 2×4:** `% de victorias`, `Goles`, `Asistencias`, `Salvadas`, `% MVP` (sobre partidos ganados), `Tiros` (con precisión), `Participación` en goles del equipo y `Demos`.
  - **Récords personales clicables (3×2 + 2×2):** `Más Goles`, `Mayor goleada`, `Gol más rápido`, `Más Asistencias`, `Más Salvadas`, `Más Demos`, `Máximo Score`, `Prórroga más larga`, `Mayor remontada` y `Mayor Bufoneada`.
  - **Estadísticas Clutch** (prórrogas, partidos a 1 gol, marcar primero, remontadas) y **Evolución de tendencias** con media móvil de 10 partidos (puntos clicables).
  - **Medallas y otras estadísticas** en listado compacto monocromo (excluyendo métricas ya presentes en KPIs) e historial de partidos analizados.
  - **Inspector detallado de partido (`MatchDetailDialog`):** línea temporal de goles (con deduplicación precisa en tiempo real), estadísticas personales, medallas y jugadores del lobby.
- **Club (`src/ui/club_page.py` & `src/club_analytics.py`)**:
  - Configuración única (editable después desde el botón discreto **`Editar club`** al final de la página): nombre del club, **selector de color principal y secundario 15×6 estilo Rocket League** y selector de integrantes con búsqueda sobre jugadores encontrados (o alta manual por nickname).
  - **Regla de partido de club:** cuentan todos los partidos en equipo (2v2, 3v3, Extras, etc.) en los que todos tus compañeros pertenecen al club.
  - **Selector multi-alineación** para filtrar estadísticas por cualquier miembro o combinación (con opción **`Alineación exacta`**) + filtro de modo.
  - **6 KPIs del club (2×3)**, **8 Récords colectivos clicables (4×2)** (`Mayor goleada`, `Más goles del club`, `Mayor remontada`, `Mejor racha`, `Prórroga más larga`, `Mejor sesión`, `Mayor paliza recibida`, `Mayor Bufoneada`) e historial de partidos del club.
- **Rivales y Compañeros (H2H)**:
  - KPIs de jugadores registrados, jugador/rival/compañero más frecuente, buscador con **debounce (130 ms)** y filtros por rol (**Todos / Rivales / Compañeros**) y modo (**Todas / 1v1 / 2v2 / 3v3 / Extras ▾**).
  - Panel derecho con nicknames previos, récords H2H separados (**Como rival** / **Como compañero**) e historial cronológico de enfrentamientos.
- **Configuración**:
  - Panel denso **2×2** (*Overlays y controles*, *Sesión y playlist activa*, *Conexión y detección*, *Sistema y mantenimiento*) con **todos los ajustes del menú del system tray** sincronizados en tiempo real.

### 3. Persistencia local SQLite (`data/tracker.db` y `data/match_telemetry.db`)
Toda tu información se guarda localmente en SQLite (protegida automáticamente dentro de `data/`):
- `data/tracker.db`: tablas `sessions`, `session_playlists`, `matches` (incluyendo `is_mvp` y `match_guid`), `mmr_history`, `players` (actualizando `last_nickname` y guardando `previous_nicknames`) y `player_encounters` (relación `teammate`/`opponent`, playlist, resultado `W`/`L` y marcador).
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
- Fuentes de datos pasivas y oficiales: lectura incremental de `Launch.log`, cliente TCP local de la Stats API oficial (`TAStatsAPI.ini` en `127.0.0.1:49123`), consultas puntuales al bridge HTTPS propio y OCR nativo opcional (`Windows.Media.Ocr`, desactivado por defecto) únicamente sobre el marcador post-partido.

---

## Atajos y Controles

| Atajo / Acción | Función |
|---|---|
| **`F8`** | Expandir / Contraer overlay de sesión (tarjeta de división, gráfica de MMR e historial reciente) *(activo con RL abierto)* |
| **`F9`** | Desbloquear / Bloquear los 3 overlays para mover, escalar, alternar visibilidad (ojo) y configurar reglas |
| **`F10`** | Restaurar la última sesión (disponible solo antes de empezar el 1.er partido de la sesión actual) |
| **Icono en bandeja del sistema** / **Pestaña Configuración** | **Abrir Estadísticas (App)**, estado (Activo / En reposo), controles de overlay (`F8`/`F9`), Auto-ocultar en partido, Botón hold Recent Players, Playlist activa (`Auto` + Core + Extras), Restaurar sesión (`F10`), Nueva sesión, Servidor MMR privado (PsyNet), Activar Stats API, OCR (desactivado por defecto), Modo Debug, Iniciar con Windows, Comprobar actualizaciones, Abrir carpeta de datos y Abrir logs |

---

## Configuración manual de `TAStatsAPI.ini` (solo si la necesitas)

El asistente inicial (o **Configuración → Stats API de Rocket League → Activar / Verificar**) configura este archivo automáticamente. Su ubicación estándar es:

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
│   ├── config.py                      ← Persistencia de config.json, club y TAStatsAPI.ini
│   ├── database.py                    ← SQLite (sesiones, partidos, MMR, jugadores y H2H)
│   ├── telemetry_database.py          ← SQLite personal (match_details, match_goals y match_events)
│   ├── session_manager.py             ← Lógica de sesiones, estimación y conciliación de MMR
│   ├── dashboard_analytics.py         ← Métricas históricas, calendario y bandas de rango
│   ├── stats_analytics.py             ← Motor de estadísticas personales, récords, clutch e inspector
│   ├── club_analytics.py              ← Motor de analítica de club, regla de equipo y alineaciones
│   ├── rank_thresholds.py             ← Lectura de umbrales de rango/división e iconos
│   ├── collectors/                    ← Launch.log, TAStatsAPI, Bridge MMR, OCR opcional y simulador
│   ├── system/                        ← Presencia de RL, Z-order, autostart, input hold, instancia única y updater
│   └── ui/                            ← Overlays (MMR, Rango, Lobby H2H), F9 común, scroll suave, App Desktop (Resumen, Estadísticas, Club, Rivales, Configuración) y bandeja
├── installer/                         ← Instalador/actualizador portátil con GUI (`RocketStatsInstaller.exe`)
├── server-go/                         ← Microservicio puente privado en Go hacia PsyNet (Linux ARM64)
├── tools/                             ← Utilidades auxiliares (`update_thresholds.py` para RL Tracker)
├── assets/ranks/                      ← 23 iconos de rango + `thresholds.json`
├── tests/                             ← Suite de 120 tests unitarios y de UI (`pytest`)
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
.\.venv\Scripts\python.exe -m pytest -v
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
