# RocketStats Bridge (`server-go`)

Microservicio HTTP privado y ligero en Go puro (`CGO_ENABLED=0`) pensado para correr en una instancia **Oracle Cloud Linux ARM64 (Ampere)** y servir el MMR de Rocket League a tu overlay en Python (`RocketStats`) y al de tus amigos (hasta ~10 personas) usando **una única cuenta secundaria dedicada de Epic Games**.

Está basado en [`github.com/dank/rlapi`](https://github.com/dank/rlapi) y protege la cuenta secundaria mediante:
- **Cola secuencial estricta** (1 único worker en segundo plano, nunca 2 llamadas simultáneas a PsyNet, separación mínima configurable de `2000 ms` por defecto).
- **Caché corta en memoria** (`25 s` por defecto) protegida con `sync.RWMutex`.
- **Freno automático (circuit breaker)** ante límites de llamadas (`CallLimitReached`) o fallos de autenticación / parche nuevo del juego, devolviendo HTTP `429`/`503` y cabecera `Retry-After` sin entrar en bucles de reintentos.
- **Una clave por persona** (`CLIENT_KEYS_FILE`), revocable sin reiniciar y con límite de peticiones por minuto. Comparación en tiempo constante (`crypto/subtle`).
- **Persistencia segura de sesión Epic/EOS** (`0600`) con refresco periódico en segundo plano para evitar caducidades por inactividad.

---

## Endpoints disponibles

| Endpoint | Autenticación | Descripción |
| :--- | :--- | :--- |
| `GET /health` | No | Estado básico del proceso (`status`, `in_cooldown`, `queue_depth`, `queue_capacity`, `uptime_seconds`). No expone claves ni datos privados. |
| `GET /v1/mmr?platform=epic&id=<ID>` | **Sí** (`Authorization: Bearer <TU_CLAVE>` o `X-API-Key: <TU_CLAVE>`) | Devuelve el MMR/rango por modo de juego, `reward_levels`, `fetched_at_utc`, `timestamp_utc` y `cached: true/false`. |

Plataformas aceptadas en `platform`: `epic`, `steam`, `ps4`, `ps5`, `psn`, `xbox`, `switch`.  
También admite el formato canónico de PsyNet: `GET /v1/mmr?player_id=Steam|76561197960287930|0`.

> **Nota sobre el valor de MMR:** PsyNet devuelve internamente `MMR`/`Mu` en escala reducida (ej. `55.75`). El servidor devuelve tanto `raw_mmr` como **`skill_rating`** (`round(raw_mmr * 20 + 100)`, ej. `1215`), que es el MMR habitual de BakkesMod, Tracker Network y RocketStats.

---

## 1. Cómo compilar para Linux ARM64

Todo el proyecto es **Go puro** (`CGO_ENABLED=0`, sin dependencias de C ni SQLite).

### Opción A: Compilación cruzada desde Windows (tu PC)

Desde PowerShell dentro de `RocketStats\server-go`:

```powershell
$env:GOOS="linux"
$env:GOARCH="arm64"
$env:CGO_ENABLED="0"
go build -trimpath -ldflags="-s -w" -o .\bin\rocketstats-bridge-linux-arm64 .\cmd\server
```

Luego subes el binario y los archivos base a tu servidor Oracle Cloud:

```powershell
# Crear carpeta destino en Oracle Cloud
ssh -i "C:\ruta\a\tu-clave.key" ubuntu@IP_DE_TU_SERVIDOR "sudo mkdir -p /opt/rocketstats-bridge/data && sudo chown -R ubuntu:ubuntu /opt/rocketstats-bridge"

# Subir binario, .env.example y archivo systemd
scp -i "C:\ruta\a\tu-clave.key" `
  .\bin\rocketstats-bridge-linux-arm64 `
  .\.env.example `
  .\client_keys.example.txt `
  .\deploy\rocketstats-bridge.service `
  ubuntu@IP_DE_TU_SERVIDOR:/opt/rocketstats-bridge/

# Renombrar y dar permisos de ejecucion
ssh -i "C:\ruta\a\tu-clave.key" ubuntu@IP_DE_TU_SERVIDOR "mv /opt/rocketstats-bridge/rocketstats-bridge-linux-arm64 /opt/rocketstats-bridge/rocketstats-bridge && chmod +x /opt/rocketstats-bridge/rocketstats-bridge"
```

### Opción B: Compilación nativa directamente en Oracle Cloud (Ubuntu ARM64)

Si prefieres instalar Go 1.24.5+ en la instancia ARM64 y compilar allí mismo:

```bash
# Instalar Go 1.24.5 para ARM64 (una sola vez)
curl -LO https://go.dev/dl/go1.24.5.linux-arm64.tar.gz
sudo rm -rf /usr/local/go
sudo tar -C /usr/local -xzf go1.24.5.linux-arm64.tar.gz
echo 'export PATH=$PATH:/usr/local/go/bin' >> ~/.bashrc
source ~/.bashrc
go version

# Compilar dentro de /opt/rocketstats-bridge
cd /opt/rocketstats-bridge
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o rocketstats-bridge ./cmd/server
```

---

## 2. Primer inicio de sesión con tu cuenta secundaria de Epic Games

Usa **siempre una cuenta secundaria dedicada** de Epic Games (nunca tu cuenta principal), y asegúrate de haber entrado a Rocket League al menos una vez con ella para que tenga perfil en PsyNet.

### Método recomendado en servidor sin navegador (`-auth-device`)

Conéctate por SSH al servidor y ejecuta:

```bash
cd /opt/rocketstats-bridge
./rocketstats-bridge -auth-device
```

Verás algo como:
```text
1. Abre esta URL en tu navegador:
   https://www.epicgames.com/activate
2. Introduce este codigo:
   ABCD-EFGH
Esperando confirmacion en Epic Games...
```

1. Abre ese enlace desde tu PC o móvil habiendo iniciado sesión con la **cuenta secundaria** de Epic.
2. Introduce el código y autoriza.
3. El programa guardará automáticamente el token de refresco en `./data/epic_session.json` con permisos estrictos **`0600`** (solo lectura/escritura para el usuario `ubuntu`).

### Método alternativo por código de navegador (`-auth-code`)

Si prefieres el flujo clásico de EGS (`examples/setup` de `rlapi`):

```bash
cd /opt/rocketstats-bridge
./rocketstats-bridge -auth-code
```

1. Abre la URL que aparece en consola usando tu cuenta secundaria de Epic.
2. Copia el campo `"authorizationCode"` del JSON que muestra Epic.
3. Pégalo en la terminal y pulsa Enter. Se guardará igualmente en `./data/epic_session.json` con permisos `0600`.

> El servidor refresca automáticamente el token en segundo plano cada 6 horas (`SESSION_REFRESH_INTERVAL_HOURS=6`) para que la sesión no caduque aunque nadie juegue durante días.

---

## 3. Configurar `.env` y dejarlo corriendo con `systemd`

### 3.1. Crear `.env`

```bash
cd /opt/rocketstats-bridge
cp .env.example .env
chmod 600 .env
```

Crea una clave para cada persona (repite la última línea cambiando el nombre):

```bash
cp client_keys.example.txt data/client_keys.txt
chmod 600 data/client_keys.txt
echo "ana = $(openssl rand -hex 32)" >> data/client_keys.txt
```

Envía a cada uno **solo su clave** por un canal privado; la pega en la app, en el diálogo del servidor MMR. Para quitarle el acceso a alguien, borra su línea: no hay que reiniciar.

> No escribas claves en el código ni las subas a Git. Si una se filtra, cámbiala: borrarla del repositorio no basta, porque sigue en el historial.

En `.env` deja `CLIENT_KEYS_FILE=./data/client_keys.txt`. `BRIDGE_API_KEY` (una clave compartida por todos) sigue funcionando, pero es opcional.  
Mantén `HOST=127.0.0.1` si vas a usar Caddy o Nginx con HTTPS (muy recomendado).

### 3.2. Instalar y activar el servicio `systemd`

```bash
sudo cp /opt/rocketstats-bridge/deploy/rocketstats-bridge.service /etc/systemd/system/rocketstats-bridge.service
sudo systemctl daemon-reload
sudo systemctl enable --now rocketstats-bridge
```

Comandos útiles del día a día:

```bash
# Ver estado del servicio
sudo systemctl status rocketstats-bridge

# Ver logs en tiempo real (cola, hits de cache, separacion en ms)
journalctl -u rocketstats-bridge -f

# Reiniciar tras cambiar .env
sudo systemctl restart rocketstats-bridge

# Probar localmente desde el propio servidor
curl -s http://127.0.0.1:8080/health | jq .
curl -s -H "Authorization: Bearer TU_BRIDGE_API_KEY" \
  "http://127.0.0.1:8080/v1/mmr?platform=steam&id=76561197960287930" | jq .
```

---

## 4. Puertos en Oracle Cloud y HTTPS con Caddy (MUY recomendado)

> **Importante:** Nunca envíes las claves por HTTP sin cifrar por Internet. Pon el servidor Go escuchando solo en `127.0.0.1:8080` y coloca **Caddy** (o Nginx) delante para servir HTTPS automático con Let's Encrypt.

### 4.1. Ingress Rules en Oracle Cloud (OCI Console)

En la consola web de Oracle Cloud:
1. Ve a **Networking -> Virtual Cloud Networks (VCN)** -> tu VCN -> tu **Public Subnet** -> **Default Security List**.
2. Añade **Ingress Rules** (solo si usas Caddy/Nginx con HTTPS):
   - Source CIDR: `0.0.0.0/0`, Protocol: `TCP`, Destination Port Range: `80` (necesario para renovación automática de certificados Let's Encrypt).
   - Source CIDR: `0.0.0.0/0`, Protocol: `TCP`, Destination Port Range: `443` (tráfico HTTPS de tus overlays).
   - **NO abras el puerto `8080`** al exterior si usas Caddy/Nginx.

### 4.2. Firewall dentro de Ubuntu en Oracle Cloud

Las imágenes de Ubuntu de Oracle Cloud suelen usar `iptables` o `ufw`:

```bash
# Si usas UFW:
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable

# Si usas iptables por defecto de OCI (abre 80 y 443 antes de la regla REJECT):
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

### 4.3. Ejemplo mínimo con Caddy (HTTPS automático en 2 minutos)

Si apuntas un dominio o subdominio (por ejemplo `mmr.tudominio.com`, o un subdominio gratuito de DuckDNS como `rocketstats-tuusuario.duckdns.org`) a tu IP `IP_DE_TU_SERVIDOR`:

```bash
sudo apt update && sudo apt install -y caddy
```

Edita `/etc/caddy/Caddyfile`:

```caddyfile
mmr.tudominio.com {
    reverse_proxy 127.0.0.1:8080
}
```

Recarga Caddy:

```bash
sudo systemctl reload caddy
```

Caddy obtendrá y renovará automáticamente el certificado TLS/HTTPS, y el tráfico entre los PCs de tus amigos y el servidor irá cifrado de extremo a extremo.

---

## 5. Qué hacer cuando Rocket League saque un parche nuevo

Cada vez que Psyonix actualiza Rocket League pueden cambiar tres valores que PsyNet valida al conectar:
1. `RL_GAME_VERSION` (ej. `261208.8323.537086`)
2. `RL_FEATURE_SET` (ej. `PrimeUpdate61_...`)
3. `RL_BUILD_SECRET` (cabecera `PsyBuildSecret`)

Si ocurre un parche y PsyNet rechaza la conexión, verás un log muy claro en `journalctl -u rocketstats-bridge -f`:
> `PSYNET VERSION/BUILD REJECTED: Rocket League likely released a patch; pausing upstream retries`

El freno automático detendrá los reintentos agresivos y devolverá HTTP `503` para que tu overlay active el plan B mientras actualizas.

### Forma rápida (recomendada): actualizar `dank/rlapi`

El mantenedor de `dank/rlapi` suele publicar un tag nuevo poco después de cada parche (mediante su workflow automático `update-version.yml`). En ese caso, deja vacías las variables `RL_*` en `.env` y solo recompila con la última versión:

```bash
cd RocketStats/server-go
go get github.com/dank/rlapi@latest
go mod tidy
# Recompila para linux/arm64, sube el binario y ejecuta:
# sudo systemctl restart rocketstats-bridge
```

### Forma manual (sin esperar a un release de `rlapi`)

Si necesitas actualizar al instante sin esperar al nuevo tag de `rlapi`:
1. Extrae `PsyBuildID` (`RL_GAME_VERSION`) y `FeatureSet` (`RL_FEATURE_SET`) desde tu `RocketLeague.exe` actualizado usando la utilidad incluida en el repositorio `dank/rlapi` (`tools/version`):
   ```bash
   git clone --depth 1 https://github.com/dank/rlapi.git /tmp/rlapi
   cd /tmp/rlapi/tools/version
   go run . "C:\Program Files\Epic Games\rocketleague\Binaries\Win64\RocketLeague.exe"
   ```
2. Si Psyonix también cambió `PsyBuildSecret`, revisa los commits/PRs recientes de `dank/rlapi` (o captura `Auth/AuthPlayer/v2` con `tools/frida` + `tools/mitm`).
3. Añade los nuevos valores en `/opt/rocketstats-bridge/.env`:
   ```env
   RL_GAME_VERSION=NUEVA_VERSION
   RL_FEATURE_SET=NUEVO_FEATURE_SET
   RL_BUILD_SECRET=NUEVO_BUILD_SECRET
   ```
4. Reinicia el servicio (no hace falta recompilar):
   ```bash
   sudo systemctl restart rocketstats-bridge
   ```

---

## Pruebas unitarias en local

```bash
go test -v ./...
```
