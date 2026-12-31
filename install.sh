#!/usr/bin/env bash
# Instala y configura los plugins de Diodon de este directorio.
#
# Hace (todo sin root):
#   1. Compila el typelib de Diodon desde el GIR que diodon-dev instala
#      (el paquete no lo compila; sin él los plugins python no ven la API).
#   2. Enlaza los plugins en ~/.local/share/diodon/plugins/
#   3. Crea el shim del loader de Python de libpeas:
#      Diodon 1.13 habilita el loader "python" y busca libpythonloader.so,
#      pero Ubuntu solo empaqueta libpython3loader.so. Se crea un symlink
#      y se redirige la búsqueda con PEAS_PLUGIN_LOADERS_DIR.
#   4. Crea el override de autostart de usuario para que diodon arranque
#      con esa variable de entorno en cada sesión.
#   5. Activa los plugins en gsettings (net.launchpad.Diodon.plugins).
#
# Uso: ./install.sh
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
PLUGINS_DIR="$HOME/.local/share/diodon/plugins"
LOADERS_DIR="$HOME/.local/lib/peas-loaders"
GIR_DIR="$HOME/.local/share/gir-1.0"
PLUGINS=(ollama-translate url-guard secret-filter history-export extractor)   # nuevos plugins aquí

# --- 1. typelib de Diodon ---------------------------------------------------
GIR="/usr/share/gir-1.0/Diodon-1.0.gir"
TYPELIB="$GIR_DIR/Diodon-1.0.typelib"
if [ -f "$GIR" ]; then
    if [ ! -f "$TYPELIB" ] || [ "$GIR" -nt "$TYPELIB" ]; then
        mkdir -p "$GIR_DIR"
        g-ir-compiler "$GIR" -o "$TYPELIB"
        echo "[1/5] typelib Diodon compilado en $TYPELIB"
    else
        echo "[1/5] typelib Diodon ya compilado y al día"
    fi
else
    echo "[1/5] AVISO: no existe $GIR (¿está instalado diodon-dev?)" >&2
fi

# --- 2. enlace de plugins ----------------------------------------------------
mkdir -p "$PLUGINS_DIR"
MODULES=()
for plugin in "${PLUGINS[@]}"; do
    if [ ! -d "$SRC/$plugin" ]; then
        echo "aviso: no existe $SRC/$plugin, saltando" >&2
        continue
    fi
    ln -sfn "$SRC/$plugin" "$PLUGINS_DIR/$plugin"
    descriptor=$(find "$SRC/$plugin" -maxdepth 1 -name '*.plugin' | head -1)
    module=$(grep '^Module=' "$descriptor" | cut -d= -f2)
    MODULES+=("$module")
    echo "[2/5] plugin enlazado: $plugin (módulo: $module)"
done

# módulo compartido entre plugins (los plugins lo importan por sys.path)
if [ -f "$SRC/diodon_common.py" ]; then
    cp "$SRC/diodon_common.py" "$PLUGINS_DIR/diodon_common.py"
    echo "[2/5] módulo compartido instalado: diodon_common.py"
fi

# --- 3. shim del loader de python --------------------------------------------
SYS_LOADER="/usr/lib/x86_64-linux-gnu/libpeas-1.0/loaders/libpython3loader.so"
if [ ! -f "$SYS_LOADER" ]; then
    SYS_LOADER=$(find /usr/lib* -name 'libpython3loader.so' 2>/dev/null | head -1)
fi
if [ -n "${SYS_LOADER:-}" ] && [ -f "$SYS_LOADER" ]; then
    mkdir -p "$LOADERS_DIR/python"
    ln -sfn "$SYS_LOADER" "$LOADERS_DIR/python/libpythonloader.so"
    echo "[3/5] shim del loader python: $LOADERS_DIR/python/libpythonloader.so"
else
    echo "[3/5] AVISO: no se encontró libpython3loader.so; los plugins python no cargarán" >&2
fi

# --- 4. override de autostart --------------------------------------------------
AUTOSTART_DIR="$HOME/.config/autostart"
SYS_AUTOSTART="/etc/xdg/autostart/diodon-autostart.desktop"
mkdir -p "$AUTOSTART_DIR"
if [ -f "$SYS_AUTOSTART" ]; then
    sed "s|^Exec=diodon$|Exec=env PEAS_PLUGIN_LOADERS_DIR=$LOADERS_DIR diodon|" \
        "$SYS_AUTOSTART" > "$AUTOSTART_DIR/diodon-autostart.desktop"
    echo "[4/5] autostart de usuario actualizado (inyecta PEAS_PLUGIN_LOADERS_DIR)"
else
    cat > "$AUTOSTART_DIR/diodon-autostart.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Diodon
Comment=GTK+ Clipboard Manager
Icon=diodon
Exec=env PEAS_PLUGIN_LOADERS_DIR=$LOADERS_DIR diodon
Terminal=false
Categories=GTK;GNOME;Utility;
EOF
    echo "[4/5] autostart de usuario creado (no existía entrada de sistema)"
fi

# override del .desktop de usuario: el lanzado desde la rejilla de apps
# (y cualquier lanzador que use esta entrada) también lleva la variable
DESKTOP_SYS="/usr/share/applications/diodon.desktop"
DESKTOP_USER="$HOME/.local/share/applications/diodon.desktop"
if [ -f "$DESKTOP_SYS" ]; then
    mkdir -p "$(dirname "$DESKTOP_USER")"
    if grep -q '^Exec=env PEAS_PLUGIN_LOADERS_DIR' "$DESKTOP_USER" 2>/dev/null; then
        echo "[4/5] override de .desktop ya actualizado"
    else
        sed "s|^Exec=diodon|Exec=env PEAS_PLUGIN_LOADERS_DIR=$LOADERS_DIR diodon|" \
            "$DESKTOP_SYS" > "$DESKTOP_USER"
        echo "[4/5] override de .desktop creado (rejilla de apps con variable)"
    fi
fi

# --- 5. activación en gsettings --------------------------------------------------
if [ ${#MODULES[@]} -gt 0 ]; then
    MODULE_LIST=$(printf ", '%s'" "${MODULES[@]}")
    MODULE_LIST="[${MODULE_LIST:2}]"
    python3 - "$MODULE_LIST" <<'EOF'
import sys, ast
from gi.repository import Gio

wanted = ast.literal_eval(sys.argv[1])  # lista generada por este script
settings = Gio.Settings.new('net.launchpad.Diodon.plugins')
active = settings.get_strv('active-plugins')
added = [m for m in wanted if m not in active]
if added:
    settings.set_strv('active-plugins', active + added)
    print('[5/5] plugins activados:', ', '.join(added))
else:
    print('[5/5] plugins ya activos:', ', '.join(wanted))
EOF
fi

echo ""
echo "Listo. Reinicia diodon para cargar los plugins:"
echo "  pkill -x diodon; sleep 1; PEAS_PLUGIN_LOADERS_DIR=$LOADERS_DIR setsid diodon &"
echo "Logs: ~/.local/state/diodon/ollama-translate.log"