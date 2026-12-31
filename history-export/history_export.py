# -*- coding: utf-8 -*-
"""
History Export — plugin para Diodon.

Exporta el historial del portapapeles a un archivo JSONL (un item por
línea) para respaldo, auditoría o migración:

    diodon export                     # -> ~/diodon-history-<timestamp>.jsonl
    diodon export /ruta/salida.jsonl

Cada línea es un JSON con: origen, categoría, checksum, label y el
contenido — `text` para items de texto, o metadatos (`type`,
`mime_type`) para el resto. La fecha NO suele incluirse: Diodon 1.13
devuelve NULL en get_date_copied() para los items del historial.

AVISO: el archivo exportado contiene el texto REAL del portapapeles
(incluye posibles secretos); trátalo como confidencial. El log del
plugin nunca registra contenido, solo conteos y rutas.

Logs: ~/.local/state/diodon/history-export.log
"""

import gi

gi.require_version('Diodon', '1.0')
gi.require_version('Gtk', '3.0')
gi.require_version('Peas', '1.0')
gi.require_version('PeasGtk', '1.0')
from gi.repository import GObject, Peas, PeasGtk, Diodon, GLib, Gio, Gtk  # noqa: E402

import json
import os
import sys
import time

# diodon_common vive en la raíz de plugins (install.sh lo copia ahí)
sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from diodon_common import register_cli_action, unpack_action_args  # noqa: E402

STATE_DIR = os.path.join(
    os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state')),
    'diodon')
LOG_PATH = os.path.join(STATE_DIR, 'history-export.log')


def log(msg):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write('[%s] %s\n' % (stamp, msg))
    except OSError:
        pass


def _date_iso(item):
    """ISO-8601 del fecha de copia, o None si no se puede obtener.

    Nota: en Diodon 1.13 get_date_copied() devuelve NULL para los items
    cargados del almacenamiento, así que normalmente no habrá fecha en
    el export (se intenta de todas formas por compatibilidad futura).
    """
    try:
        dt = item.get_date_copied()
    except Exception:
        return None
    if dt is None:
        return None
    try:
        return dt.format_iso8601()
    except Exception:
        try:
            return dt.format('%Y-%m-%dT%H:%M:%S')
        except Exception:
            return None


def item_to_record(item):
    """Metadatos + contenido de un item como dict (JSON-sutable)."""
    rec = {}
    date = _date_iso(item)
    if date:
        rec['date'] = date
    for field, meth in (('origin', 'get_origin'),
                        ('checksum', 'get_checksum'),
                        ('label', 'get_label')):
        try:
            value = getattr(item, meth)()
        except Exception:
            continue
        if value is not None:
            rec[field] = value
    try:
        cat = item.get_category()
        rec['category'] = cat.value_nick or cat.value_name
    except Exception:
        pass
    # contenido: texto real si existe; si no, metadatos del payload
    try:
        text = item.get_text()
        if text:
            rec['type'] = 'text'
            rec['text'] = text
            return rec
    except Exception:
        pass
    try:
        rec['type'] = 'image'
        rec['mime_type'] = item.get_mime_type()
    except Exception:
        rec['type'] = 'other'
    return rec


# ----------------------------------------------------------------------
# Plugin
# ----------------------------------------------------------------------

class HistoryExportPlugin(
        GObject.Object, Peas.Activatable, PeasGtk.Configurable):
    """Exporta el historial del portapapeles a JSONL bajo demanda."""

    __gtype_name__ = 'HistoryExportPlugin'

    object = GObject.Property(type=GObject.Object)

    def do_activate(self):
        self.controller = self.object
        self._app_action = None
        self._register_app_action()
        log('activated')

    def do_deactivate(self):
        try:
            if self._app_action is not None:
                app = Gio.Application.get_default()
                if app is not None:
                    app.remove_action('export')
            log('deactivated')
        except Exception as e:
            log('deactivate error: %s' % e)

    def do_update_state(self):
        pass

    # ------------------------------------------------------------------
    # Comando:  diodon export [archivo.jsonl]
    #
    # Mismo mecanismo que 'diodon translate' (ver notas del README):
    # Gio.SimpleAction en la GApplication por defecto, NO
    # Controller.add_command_line_action() (delegate de Vala que
    # PyGObject no sabe marshaliar).
    # ------------------------------------------------------------------

    def _register_app_action(self):
        self._app_action = register_cli_action(
            self.controller, 'export', self._on_export_activated,
            'Export clipboard history to a JSONL file', log)

    def _on_export_activated(self, action, parameter):
        self._handle_export(unpack_action_args(parameter))

    def _handle_export(self, args):
        out = args[0] if args else os.path.join(
            os.path.expanduser('~'),
            'diodon-history-%s.jsonl' % time.strftime('%Y%m%d-%H%M%S'))
        out = os.path.abspath(os.path.expanduser(out))
        self._export_path = out
        log('export requested -> %s' % out)
        try:
            self.controller.get_recent_items(
                None, Diodon.ClipboardTimerange.ALL, None,
                self._on_items_ready)
        except Exception as e:
            log('export error (get_recent_items): %s' % e)

    def _on_items_ready(self, source, res):
        try:
            items = self.controller.get_recent_items_finish(res)
        except Exception as e:
            log('export error (get_recent_items_finish): %s' % e)
            items = None

        if items is not None:
            out = getattr(self, '_export_path', None)
            count = 0
            try:
                with open(out, 'w', encoding='utf-8') as f:
                    for item in (items or []):
                        try:
                            rec = item_to_record(item)
                        except Exception:
                            continue
                        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
                        count += 1
                log('export done: %d items -> %s' % (count, out))
            except OSError as e:
                log('export error (writing %s): %s' % (out, e))

    # ------------------------------------------------------------------
    # UI de configuración: Preferences -> Plugins -> History Export ->
    # Preferences (PeasGtk.Configurable). El plugin no tiene opciones:
    # se muestra el uso y los campos del export.
    # ------------------------------------------------------------------

    def do_create_configure_widget(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(12)
        label = Gtk.Label()
        label.set_line_wrap(True)
        label.set_xalign(0.0)
        label.set_markup(
            'Este plugin no tiene opciones configurables.\n\n'
            'Uso: <tt>diodon export [archivo.jsonl]</tt> — exporta el\n'
            'historial del portapapeles a JSONL (sin fecha: Diodon 1.13\n'
            'devuelve NULL en get_date_copied).\n'
            'Campos: origin, checksum, label, category, type, text.\n'
            'Logs: ~/.local/state/diodon/history-export.log')
        box.pack_start(label, True, True, 0)
        box.show_all()
        return box