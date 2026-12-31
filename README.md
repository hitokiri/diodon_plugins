# Plugins para Diodon

Plugins para [Diodon](https://github.com/diodon-dev/diodon) (gestor de
portapapeles GTK+) desarrollados en **Python** vía libpeas.

```
.
├── install.sh              # instalación/configuración completa (sin root)
├── ollama-translate/       # traduce el portapapeles con Ollama
│   ├── ollama-translate.plugin   # descriptor libpeas
│   └── ollama_translate.py       # plugin
├── url-guard/              # oculta/enmascara/colorea items por dominio
│   ├── url-guard.plugin
│   └── url_guard.py
├── secret-filter/          # enmascara/bloquea secretos por contenido
│   ├── secret-filter.plugin
│   └── secret_filter.py
├── history-export/         # exporta el historial a JSONL
│   ├── history-export.plugin
│   └── history_export.py
├── test/
│   ├── mock-ollama.py      # mock de la API de Ollama para probar sin modelo
│   ├── probe/              # sondas de diagnóstico del loader
│   └── probe2/
└── diodon-plugins-ref/     # repo de referencia (plugins en Vala, no instalar)
```

## Instalación

```bash
./install.sh
pkill -x diodon; sleep 1
PEAS_PLUGIN_LOADERS_DIR=$HOME/.local/lib/peas-loaders setsid diodon &
```

`install.sh` es idempotente y hace todo sin root:

1. Compila `Diodon-1.0.typelib` desde el GIR que instala `diodon-dev`
2. Enlaza los plugins en `~/.local/share/diodon/plugins/`
3. Crea el shim del loader de Python (ver [notas técnicas](#notas-técnicas))
4. Crea el override de autostart de usuario con `PEAS_PLUGIN_LOADERS_DIR`
5. Activa los plugins en `gsettings net.launchpad.Diodon.plugins`

Requisitos: `diodon`, `diodon-dev` (GIR + headers), `libpeas-1.0-0` con
`libpython3loader.so`, `python3-gi`, `g-ir-compiler`.

## Plugin: ollama-translate

Traduce texto copiado al portapapeles usando un servidor
[Ollama](https://ollama.com) local.

### Modos

- **Automático** (configurable): cada item de texto nuevo que llega al
  portapapeles se traduce (auto-detecta el idioma origen) y la traducción
  se agrega al historial de Diodon como un item más. Se pega desde el menú
  de siempre.
- **Manual**:
  ```bash
  diodon translate                 # traduce el item actual del portapapeles
  diodon translate hello world     # traduce el texto dado
  ```
  Útil para enlazar a un atajo de teclado.

### Configuración

`~/.config/diodon/ollama-translate.json` (se crea con defaults al primer
arranque; el plugin la recarga en caliente al editarla):

| clave | default | descripción |
|---|---|---|
| `enabled` | `true` | mata interruptor del plugin |
| `auto_translate` | `true` | traducción automática al copiar |
| `model` | `gemma3:12b-it-qat` | modelo de Ollama a usar |
| `target_language` | `es` | idioma destino |
| `ollama_url` | `http://localhost:11434` | servidor Ollama |
| `min_length` / `max_length` | `3` / `5000` | filtros de tamaño del texto |
| `timeout` | `120` | timeout HTTP en segundos |
| `temperature` | `0.2` | temperatura del modelo |
| `clipboard_types` | `["CLIPBOARD"]` | también puede incluir `"PRIMARY"` |
| `dedup_seconds` | `90` | no re-traducir texto recién traducido |
| `verbose` | `false` | log detallado (textos copiados/traducciones) |

### Logs

`~/.local/state/diodon/ollama-translate.log` — siempre visible; con `verbose:
true` registra cada copia detectada y cada traducción.

### Pruebas sin cargar el modelo

```bash
python3 test/mock-ollama.py 11435 &        # mock instantáneo
# editar config: "ollama_url": "http://localhost:11435"
echo "hola mundo" | xclip -selection clipboard
tail -f ~/.local/state/diodon/ollama-translate.log
```

## Plugin: url-guard

Aplica reglas por dominio a los items del menú de Diodon. Procesa el menú
cada vez que se regenera (al copiar algo nuevo o al activar el plugin).

### Acciones

| acción | efecto |
|---|---|
| `hide` | el item **no aparece en el menú** (sigue en el historial interno) |
| `block` | el item **no se queda en el historial**: los nuevos se eliminan al llegar y los ya existentes se **purgan** al activar el plugin o al recargar la configuración |
| `mask` | el item se muestra enmascarado (p.ej. `********`). **Al hacer clic se pega el contenido real** — el enmascarado es solo visual |
| `color` | tiñe el texto del item (hex `#rrggbb`) para identificar el sitio de origen |

Una regla puede combinar `action` + `color` (p.ej. enmascarar Y pintar de
rojo). **La primera regla que matchee gana** (el orden de `rules` es la
prioridad).

### Patrones

Los patrones se comparan contra el primer URL (`http(s)://...`) del item:

| patrón | matchea |
|---|---|
| `banco.chase.com` | el dominio exacto (con o sin `www.`) |
| `*.chase.com` | `chase.com` y cualquier subdominio |
| `github.com/diodon-dev/*` | dominio + glob sobre la ruta |
| `*.interna.corp/admin/*` | wildcard de dominio + glob de ruta |

Ejemplos de reglas:

```json
{"pattern": "banco.chase.com", "action": "mask", "color": "#ef4444"},
{"pattern": "*.empresa-interna.com", "action": "hide"},
{"pattern": "pastebin.com/raw/*", "action": "block"},
{"pattern": "github.com", "color": "#8957e5"}
```

Limitación: solo se matchea contra el texto visible del item (el label
del menú); si copias un URL enterrado en un texto largo truncado, podría
no alcanzar a verse el dominio. (secret-filter sí detecta sobre el texto
completo.) Además, el menú de Diodon solo muestra los ~10 items más
recientes: los más antiguos salen del menú (siguen en el historial) hasta
que se copian de nuevo.

### Configuración

`~/.config/diodon/url-guard.json` (se crea sola; recarga en caliente):

```json
{
  "enabled": true,
  "rules": [
    {"pattern": "banco.chase.com", "action": "mask", "color": "#ef4444"},
    {"pattern": "*.empresa-interna.com", "action": "hide"},
    {"pattern": "github.com", "color": "#8957e5"}
  ],
  "mask_char": "*",
  "mask_style": "full",
  "case_sensitive": false,
  "verbose": false
}
```

| clave | default | descripción |
|---|---|---|
| `mask_char` | `*` | carácter del enmascarado (prueba `•`) |
| `mask_style` | `full` | `full` = todo asteriscos; `domain` = conserva `https://dominio` y enmascara el resto |
| `case_sensitive` | `false` | distinguir mayúsculas en patrones |
| `verbose` | `false` | log detallado + estado del menú tras procesar |

Logs: `~/.local/state/diodon/url-guard.log`.

### Prueba rápida

```bash
printf 'https://banco.chase.com/secreto' | xclip -selection clipboard
tail -f ~/.local/state/diodon/url-guard.log
```

y abre el menú de Diodon: el item debe verse enmascarado (y del color
definido). Con `verbose: true` el log muestra el menú completo tras
procesar.

### Ideas futuras

- match por ruta completa ya disponible (`dominio/ruta/*`); falta
  enmascarar también en la búsqueda de Diodon
- purga opcional de items ya existentes que matcheen reglas `block`
- interactuar con ollama-translate: no traducir items bloqueados

## Plugin: secret-filter

Detecta secretos en el portapapeles (claves de API, tokens, contraseñas,
claves privadas, JWTs, URLs con credenciales…) y actúa sobre ellos. A
diferencia de url-guard (matchea por dominio), este matchea por
**contenido**.

### Acciones

| acción | efecto |
|---|---|
| `mask` | reemplaza SOLO la porción detectada del label por `••••••`, conservando el resto del texto. **Al hacer clic se pega el contenido real** — el enmascarado es visual |
| `block` | el item **no se queda en el historial**: se elimina al llegar y se envía una notificación de escritorio |

La detección usa el **texto completo** del item (obtenido del historial
con `get_recent_items`), no el label del menú: Diodon trunca los labels a
~50 chars, y un secreto puede quedar a medio mostrar. Si el secreto cae
más allá del truncado, en `mask` no hay nada visible que ocultar (el log
lo anota) y en `block` de todos modos se elimina.

### Patrones builtin

`aws-access-key` (AKIA…), `github-token` (ghp_/gho_/…), `gitlab-token`
(glpat-…), `slack-token` (xox…), `stripe-secret-key` (sk_live/…), `jwt`
(eyJ…), `private-key` (-----BEGIN … PRIVATE KEY-----),
`url-with-credentials` (`scheme://user:pass@`), `password-assignment`
(password/pwd/contraseña/secret `:=` valor) y `api-key-assignment`
(api_key/access_token/auth_token `:=` valor).

Solo patrones de alta confianza para evitar falsos positivos: texto como
"la password es importante" NO matchea.

### Configuración

`~/.config/diodon/secret-filter.json` (se crea sola; recarga en caliente):

```json
{
  "enabled": true,
  "action": "mask",
  "use_builtin_patterns": true,
  "extra_patterns": ["MIORG-[A-Z]{4}-\\d{6}"],
  "disabled_patterns": [],
  "mask_char": "•",
  "notify": true,
  "verbose": false
}
```

| clave | default | descripción |
|---|---|---|
| `action` | `mask` | `mask` o `block` |
| `use_builtin_patterns` | `true` | usar los patrones builtin |
| `extra_patterns` | `[]` | regex propios (sintaxis de Python `re`) |
| `disabled_patterns` | `[]` | nombres de builtin a desactivar |
| `mask_char` | `•` | carácter del enmascarado |
| `notify` | `true` | notificación de escritorio al bloquear |
| `verbose` | `false` | log detallado + estado del menú tras procesar |

Logs: `~/.local/state/diodon/secret-filter.log`.

### Prueba rápida

```bash
printf 'key: AKIAIOSFODNN7EXAMPLE' | xclip -selection clipboard
# abre el menú de Diodon: la clave debe verse como ••••••
# (al hacer clic se pega el contenido real)
```

### Limitaciones

- `mask` es visual: el contenido real sigue en el historial y se pega al
  hacer clic. Para que no se quede, usa `block`.
- La búsqueda de Diodon mostraría texto sin enmascarar — y no hay forma
  de enmascararla: la UI de búsqueda no está expuesta en el typelib
  (solo existe `get_items_by_search_query` en el Controller).

## Plugin: history-export

Exporta el historial del portapapeles a **JSONL** (un item por línea)
para respaldo, auditoría o migración:

```bash
diodon export                     # -> ~/diodon-history-<timestamp>.jsonl
diodon export /ruta/salida.jsonl
```

Cada línea es un JSON:

```json
{"origin": "/usr/libexec/gnome-terminal-server", "checksum": "…",
 "label": "…", "category": "text", "type": "text", "text": "contenido"}
```

- `type: "text"` trae el contenido real en `text`; los demás payloads
  salen como metadatos (`type: "image"` + `mime_type`).
- El orden es del más reciente al más antiguo.
- **AVISO**: el archivo contiene el texto REAL del portapapeles (con
  posibles secretos incluidos) — trátalo como confidencial. El log del
  plugin nunca registra contenido, solo conteos y rutas.

Limitación: el export no incluye fecha — Diodon 1.13 devuelve NULL en
`get_date_copied()` para los items cargados del historial (el plugin lo
intenta de todas formas por compatibilidad futura).

Logs: `~/.local/state/diodon/history-export.log`.

## Desarrollo

- Los plugins se enlazan por symlink: editar el código y reiniciar diodon
  basta (`pkill -x diodon; sleep 1; PEAS_PLUGIN_LOADERS_DIR=$HOME/.local/lib/peas-loaders setsid diodon &`).
- Un plugin Python = directorio en `~/.local/share/diodon/plugins/` con:
  - `<nombre>.plugin` (descriptor: `Module=<módulo>`, `Loader=python`)
  - `<módulo>.py` con UNA clase que implemente `Peas.Activatable`
    (el loader toma la primera que encuentre)
- El plugin recibe el `Diodon.Controller` en la propiedad `object`.
- Activar/desactivar: `gsettings set net.launchpad.Diodon.plugins
  active-plugins "['ollama_translate']"`.

## Seguridad

Cadena de revisión de seguridad (código + dependencias), inspirada en la
del proyecto Vaultix:

- **SonarQube** (código): análisis estático con el escáner Python. Desde
  la raíz del repo: `sonar-scanner -Dsonar.token="$SONAR_TOKEN"` (la
  configuración está en `sonar-project.properties`; el gate del proyecto
  no evalúa coverage ni duplicación).
- **semgrep** (código): reglas de seguridad `p/python` +
  `p/security-audit` dentro de la imagen de `security/`. Por defecto solo
  reporta; `SEMGREP_GATE=1` lo convierte en blocker del job.
- **osv-scanner** (dependencias): audita advisories de OSV.dev. El repo
  aún no tiene manifiestos pip (usa los bindings GI del sistema), así que
  hoy no hay nada que auditar; el chequeo se activará solo al agregar
  `requirements.txt` o lockfiles.
- **Dependabot** (`.github/dependabot.yml`): actualizaciones semanales de
  las actions de GitHub; el ecosistema `pip` queda comentado hasta que
  haya manifiestos.
- **CI** (`.github/workflows/ci.yml`): en cada push a `main` y en PR corre
  la verificación de sintaxis Python y el job `security`, que compila
  `security/Dockerfile` y ejecuta osv-scanner + semgrep sobre el repo.

Para correr la cadena de seguridad en local:

```sh
docker build -q -f security/Dockerfile -t diodon-security security
docker run --rm -v "$PWD:/workspace" diodon-security
# con semgrep como blocker:
docker run --rm -e SEMGREP_GATE=1 -v "$PWD:/workspace" diodon-security
```

## Notas técnicas

Cosas rotas/inesperadas encontradas en el camino (Ubuntu 24.04, Diodon
1.13.0, libpeas 1.36):

1. **Diodon no trae typelib de GI.** `diodon-dev` instala
   `/usr/share/gir-1.0/Diodon-1.0.gir` pero nadie lo compila a
   `.typelib`, así que `import Diodon` fallaba en Python. Solución:
   `g-ir-compiler` sobre el GIR → `~/.local/share/gir-1.0/`
   (lo hace `install.sh`).

2. **Mismatch de loader en libpeas.** `controller.vala` de Diodon hace
   `peas_engine.enable_loader("python")`, pero Ubuntu solo empaqueta
   `libpython3loader.so` (el módulo del loader `python3`). Diodon busca
   `libpythonloader.so` → no existe → plugins Python ignorados con
   `Could not load plugin loader 'python'`. Solución sin root:
   - symlink `~/.local/lib/peas-loaders/python/libpythonloader.so` →
     `libpython3loader.so` del sistema
   - lanzar diodon con `PEAS_PLUGIN_LOADERS_DIR=~/.local/lib/peas-loaders`
     (variable que libpeas honra; el override de autostart la inyecta)
   - el descriptor usa `Loader=python` (el ID que Diodon habilita)
   - alternativa con root (más limpia, un solo comando):
     `sudo ln -s libpython3loader.so /usr/lib/x86_64-linux-gnu/libpeas-1.0/loaders/libpythonloader.so`

3. **PyGObject no sabe marshaliar delegates de Vala.**
   `Controller.add_command_line_action()` recibe un delegate
   `ActionCallback`; pasale un callable de Python crashea el intérprete
   embebido (`pygi-cache.c _arg_cache_new_for_interface: code should not
   be reached`). Solución: registrar la acción directamente con
   `Gio.SimpleAction` en `Gio.Application.get_default()` — es exactamente
   lo que `add_command_line_action` hace por dentro, y `main.vala`
   despacha `diodon <accion> ...` a cualquier acción de la aplicación.

4. **Async de Vala desde Python.** Los métodos `async` (p.ej.
   `add_text_item`) se exponen como `(args..., callback)` + método
   `_finish(res)`. Funcionan pasando un callable de Python como callback;
   el trabajo pesado (HTTP) va en `threading.Thread` y los resultados
   vuelven al main loop con `GLib.idle_add`.

5. **Anti-loop de traducción.** La traducción se agrega con
   `origin="ollama-translate"`; el handler de `on-add-item` descarta esos
   items (más dedup por texto en una ventana de `dedup_seconds`).

6. **Los labels del menú vienen truncados.** Diodon recorta el label de
   cada item a ~50 chars + `...`, así que matchear contra el label se
   pierde los secretos que quedan a medio mostrar. secret-filter pide el
   texto completo de cada item del historial (`get_recent_items`, async)
   y lo mapea con los hijos del menú por posición, validando por prefijo
   (el label debe ser prefijo del texto completo; si no, fallback a
   matchear solo el label). El menú y el historial pueden no cuadrar 1:1
   (el menú omite algunos items), de ahí el fallback.

7. **`Gio.Notification.new()` acepta solo el título.** El cuerpo se fija
   con `set_body()`; pasar dos argumentos lanza `TypeError`.

8. **El historial es limitado (~10 items).** `ClipboardConfiguration`
   tiene la propiedad `recent-items-size`; lo que excede el límite se
   descarta (no es solo el menú lo que se acota). En momentitos de
   alta/baja el menú y el historial pueden no cuadrar 1:1; los plugins
   que necesitan el texto completo mapean por posición con validación
   por prefijo y fallback.

9. **`Gio.FileMonitor` emite varios `changed` por una sola escritura.**
   Un `json.dump` puede disparar 2-3 recargas de configuración; ambos
   plugins hacen debounce con `GLib.timeout_add(400, ...)`.

## Roadmap

- [x] `url-guard`: ocultar/enmascarar/colorear URLs del menú
- [x] url-guard v2: acción `block` + match por ruta (`dominio/ruta/*`)
- [x] `secret-filter`: enmascarar/bloquear secretos por contenido
      (10 patrones builtin + regex propios, detección sobre texto completo)
- [x] url-guard: purga del historial de items existentes con `block`
      (al activar y al recargar config, con debounce)
- [x] `history-export`: exportar el historial a JSONL (`diodon export`)
- [ ] Prueba con el modelo real de Ollama (cuando el sistema esté libre)
- [ ] ~~url-guard: enmascarar en búsqueda~~ descartado: la UI de búsqueda
      de Diodon no está expuesta en el typelib
- [ ] Posibles: OCR de imágenes, snippets