# Todero - Dev User Guide (MVP)

Guía para ejecutar la versión actual de Todero (MVP: chat via Telegram + gestión de credenciales y usuarios).

## Prerrequisitos

- Python 3.12+
- Una cuenta de Anthropic con API key
- Un bot de Telegram (creado via [@BotFather](https://t.me/BotFather))

## 1. Crear el bot de Telegram

1. Abre Telegram y busca `@BotFather`
2. Envía `/newbot`
3. Sigue las instrucciones (nombre y username)
4. Copia el token que te da (formato: `123456:ABC-DEF...`)

## 2. Instalar dependencias

Desde la raíz del repositorio (donde está `pyproject.toml`):

```bash
# Con uv (recomendado)
uv venv
uv sync

# O con pip
python -m venv .venv
.venv\Scripts\activate     # Windows
source .venv/bin/activate  # Linux/Mac
pip install -e .
```

## 3. Configurar variables de entorno

Copia el ejemplo y edita con tus valores:

```bash
cp todero/.env.example .env
```

Edita `.env`:

```env
ANTHROPIC_API_KEY=sk-ant-tu-key-aqui
TELEGRAM_BOT_TOKEN=123456:ABC-DEF-tu-token-aqui

# Estas no se necesitan aún en el MVP:
# OPENAI_API_KEY=sk-...
# VESPA_URL=http://vespa:8080
```

Para que Python cargue las variables, expórtalas antes de ejecutar:

```bash
# Linux/Mac
export $(cat .env | grep -v '^#' | xargs)

# Windows PowerShell
Get-Content .env | ForEach-Object {
    if ($_ -match '^([^#][^=]+)=(.*)$') {
        [Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process")
    }
}
```

## 4. Ejecutar Todero

Desde la raíz del repo (con el venv activado y las env vars exportadas):

```bash
python -m todero
```

Al iniciar:

```
Todero - Autonomous AI Agent
========================================
Enter master password: ********
Master password verified.
Todero is running with 1 channel(s). Press Ctrl+C to stop.
```

- **Primera vez**: la contraseña que ingreses se convierte en tu master password. Se usa para cifrar todas las credenciales que guardes.
- **Siguientes veces**: debes ingresar la misma contraseña. Si la olvidas, debes borrar `data/vault.key` y `data/vault_verify.bin` (perderás las credenciales cifradas).

## 5. Usar Todero desde Telegram

Abre Telegram y envía un mensaje a tu bot.

### Primera interacción (registro automático de owner)

```
Tú: Hola
Todero: ¡Hola! Soy Todero, tu agente personal...
```

El primer usuario que escriba se registra automáticamente como **owner** (dueño). Solo el owner puede gestionar usuarios y credenciales.

### Comandos disponibles (via lenguaje natural)

**Gestión de usuarios:**

```
Tú: Quién está autorizado?
Todero: [lista de usuarios autorizados]

Tú: Autoriza al usuario 123456 en telegram, se llama María
Todero: Usuario María autorizado.

Tú: Remueve al usuario 123456 de telegram
Todero: Usuario removido.
```

**Gestión de credenciales:**

```
Tú: Agrega credenciales de email. Host IMAP: imap.gmail.com, puerto 993,
    host SMTP: smtp.gmail.com, puerto 587, usuario: andy@gmail.com,
    password: mi-app-password
Todero: Credenciales almacenadas para andy@gmail.com.

Tú: Qué cuentas tengo conectadas?
Todero: [lista de service accounts con tipo, nombre y estado]

Tú: Elimina la cuenta [id]
Todero: Cuenta deshabilitada.
```

> **Nota**: En esta versión MVP las credenciales se guardan cifradas pero Todero aún no se conecta a los servicios. La validación real viene en la siguiente fase.

**Auditoría:**

```
Tú: Qué hiciste hoy?
Todero: [lista de acciones recientes con timestamps]

Tú: Muéstrame las últimas 10 acciones
Todero: [audit log formateado]
```

**Chat general:**

```
Tú: Explícame qué puedes hacer
Todero: [responde usando Claude, explicando sus capacidades]
```

## 6. Estructura de datos

Todo se guarda en el directorio `data/`:

```
data/
├── todero.db          # SQLite: conversaciones, mensajes, credenciales, usuarios, audit
├── vault.key          # Salt para cifrado (NO es la contraseña)
└── vault_verify.bin   # Token de verificación de contraseña
```

Para empezar de cero, borra el directorio `data/`.

## 7. Debugging

Ejecutar con logs detallados:

```bash
TODERO_LOG_LEVEL=DEBUG python -m todero
```

## 8. Detener

Presiona `Ctrl+C` en la terminal. Todero hace shutdown gracefully.

## Limitaciones del MVP

| Feature | Estado |
|---------|--------|
| Chat via Telegram | Funcional |
| Cifrado de credenciales | Funcional |
| Gestión de usuarios (allowlist) | Funcional |
| Audit log | Funcional |
| Auto-registro de owner | Funcional |
| Leer emails / GitHub / Notion | Pendiente (Phase 4) |
| Búsqueda cross-service | Pendiente (Phase 5) |
| Enviar emails / comentar PRs | Pendiente (Phase 6) |
| Tareas programadas | Pendiente (Phase 7) |
| Automatizaciones reactivas | Pendiente (Phase 8) |
| WhatsApp | Pendiente (Phase 9) |
