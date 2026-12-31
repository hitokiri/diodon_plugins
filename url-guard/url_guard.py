# -*- coding: utf-8 -*-
"""
URL Guard — plugin para Diodon.

Aplica reglas por dominio a los items del menú de Diodon:

  - hide:   el item no aparece en el menú (permanece en el historial
            interno, solo se oculta la entrada)
  - mask:   el item se muestra enmascarado con caracteres (por defecto
            asteriscos). Al hacer clic se pega el contenido real: el
            enmascarado es solo visual.
  - block:  el item no se queda en el historial: los nuevos se eliminan
            al llegar (on-add-item) y los ya existentes se purgan al
            activar el plugin o al recargar la configuración.
  - color:  tiñe el texto del item para identificar de dónde viene
            (una regla puede combinar action + color).

La primera regla que matchee gana (el orden de "rules" es prioridad).
Los patrones se comparan contra el hostname del primer URL del item:
  - "banco.chase.com"  -> match exacto
  - "*.chase.com"      -> chase.com y cualquiera de sus subdominios

Config: ~/.config/diodon/url-guard.json (se crea sola)
Logs:   ~/.local/state/diodon/url-guard.log
"""

import gi

gi.require_version('Diodon', '1.0')
gi.require_version('Gtk', '3.0')
gi.require_version('Peas', '1.0')
from gi.repository import GObject, Peas, Diodon, GLib, Gio, Gtk, Gdk  # noqa: E402

import fnmatch
import json
import os
import re
import time
from urllib.parse import urlparse

CONFIG_DIR = os.path.join(
    os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')),
    'diodon')
CONFIG_PATH = os.path.join(CONFIG_DIR, 'url-guard.json')

STATE_DIR = os.path.join(
    os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state')),
    'diodon')
LOG_PATH = os.path.join(STATE_DIR, 'url-guard.log')

DEFAULT_CONFIG = {
    'enabled': True,
    'rules': [],
    'mask_char': '*',
    'mask_style': 'full',
    'case_sensitive': False,
    'verbose': False,
}

EXAMPLE_RULES = [
    {'pattern': 'banco.chase.com', 'action': 'mask', 'color': '#ef4444'},
    {'pattern': '*.empresa-interna.com', 'action': 'hide'},
    {'pattern': 'github.com', 'color': '#8957e5'},
]

URL_RE = re.compile(r'https?://[^\s<>"\']+', re.IGNORECASE)
SCHEME_RE = re.compile(r'^https?://', re.IGNORECASE)


def log(msg, debug=False, config=None):
    if debug and not (config or {}).get('verbose', False):
        return
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write('[%s] %s\n' % (stamp, msg))
    except OSError:
        pass


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            user_cfg = json.load(f)
        if isinstance(user_cfg, dict):
            cfg.update(user_cfg)
    except FileNotFoundError:
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
                json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
                f.write('\n')
            log('config file created at %s' % CONFIG_PATH)
        except OSError as e:
            log('could not create config file: %s' % e)
    except (json.JSONDecodeError, OSError) as e:
        log('config error (%s); using defaults' % e)
    return cfg


# ----------------------------------------------------------------------
# Match de reglas
# ----------------------------------------------------------------------

def extract_url(text):
    """(host, path, url) del primer URL del texto, o None."""
    m = URL_RE.search(text)
    if not m:
        return None
    raw = m.group(0).rstrip('.,;')
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    host = (parsed.hostname or '').lower()
    if not host:
        return None
    return host, parsed.path or '', raw


def _strip_www(host):
    return host[4:] if host.startswith('www.') else host


def domain_matches(host, pattern, case_sensitive=False):
    if not case_sensitive:
        host = host.lower()
        pattern = pattern.lower()
    pattern = pattern.strip().lstrip('.')
    if not pattern:
        return False
    if pattern.startswith('*.'):
        base = _strip_www(pattern[2:].lstrip('.'))
        host_n = _strip_www(host)
        return host_n == base or host_n.endswith('.' + base)
    return _strip_www(host) == _strip_www(pattern)


def _split_pattern(pattern):
    """'dominio/ruta*' -> ('dominio', 'ruta*'); sin ruta -> (dominio, None)."""
    pattern = pattern.strip()
    if '/' in pattern:
        host_part, path_part = pattern.split('/', 1)
        return host_part.strip(), path_part.strip().lstrip('/')
    return pattern, None


def url_matches(text, pattern, case_sensitive=False):
    """Match de un patrón contra el primer URL del texto.

    Formatos de patrón:
      - 'dominio'            -> match exacto del hostname
      - '*.dominio'          -> dominio y subdominios
      - 'dominio/ruta*'      -> hostname + glob sobre la ruta
      - '*.dominio/ruta*'    -> wildcard de dominio + glob de ruta
    """
    extracted = extract_url(text)
    if extracted is None:
        return False
    host, path, _ = extracted
    host_pat, path_pat = _split_pattern(pattern)
    if not host_pat or not domain_matches(host, host_pat, case_sensitive):
        return False
    if path_pat is None:
        return True
    p = path.lstrip('/')
    q = path_pat
    if not case_sensitive:
        p, q = p.lower(), q.lower()
    return fnmatch.fnmatch(p, q)


def find_first_match(text, config):
    if not text:
        return None
    case_sensitive = config.get('case_sensitive', False)
    for rule in config.get('rules', []):
        if not isinstance(rule, dict):
            continue
        if url_matches(text, rule.get('pattern', ''), case_sensitive):
            return rule
    return None


def mask_text(text, config):
    char = config.get('mask_char', '*')
    style = config.get('mask_style', 'full')
    extracted = extract_url(text)
    if style == 'domain' and extracted is not None:
        m = URL_RE.search(text)
        if m is not None and not text[:m.start()].strip():
            scheme = SCHEME_RE.match(extracted[2]).group(0)
            return '%s%s %s' % (scheme, extracted[0], char * 6)
    return char * 8


def parse_color(spec):
    try:
        rgba = Gdk.RGBA()
        if rgba.parse(str(spec)):
            return rgba
    except Exception:
        pass
    return None


# ----------------------------------------------------------------------
# Búsqueda del label dentro de un menu item (defensiva: la clase
# Diodon.ClipboardMenuItem no está en el typelib y los hijos pueden
# llegar como envolturas genéricas de PyGObject)
# ----------------------------------------------------------------------

def _children_of(widget):
    kids = []
    try:
        if isinstance(widget, Gtk.Bin):
            child = widget.get_child()
            if child is not None:
                kids.append(child)
    except Exception:
        pass
    if not kids:
        try:
            if isinstance(widget, Gtk.Container):
                kids = list(widget.get_children())
        except Exception:
            pass
    return kids


def find_label(widget, depth=0):
    if depth > 6 or widget is None:
        return None
    try:
        if isinstance(widget, Gtk.Label):
            return widget
    except Exception:
        return None
    for kid in _children_of(widget):
        found = find_label(kid, depth + 1)
        if found is not None:
            return found
    return None


def describe_widget(widget):
    """Descripción diagnóstica de un widget (para verbose/diagnóstico)."""
    try:
        gtype = widget.get_type().name()
    except Exception:
        gtype = '?'
    return 'py=%s gtype=%s' % (type(widget).__name__, gtype)


# ----------------------------------------------------------------------
# Plugin
# ----------------------------------------------------------------------

class UrlGuardPlugin(GObject.Object, Peas.Activatable):
    """Aplica reglas de ocultar/enmascarar/colorear al menú de Diodon."""

    __gtype_name__ = 'UrlGuardPlugin'

    object = GObject.Property(type=GObject.Object)

    def do_activate(self):
        self.config = load_config()
        self.controller = self.object
        self._config_monitor = None
        self._config_debounce = None

        self._menu_id = self.controller.connect(
            'on-recent-menu-changed', self._on_menu_changed)
        self._add_id = self.controller.connect(
            'on-add-item', self._on_add_item)

        self._watch_config()

        # procesa el menú que ya existe
        try:
            menu = self.controller.get_recent_menu()
            if menu is not None:
                self._process_menu(menu)
        except Exception as e:
            log('could not process initial menu: %s' % e)

        # purga el historial previo de items que matcheen reglas block
        self._purge_existing()

        log('activated (rules=%d, verbose=%s)' % (
            len(self.config.get('rules', [])),
            self.config.get('verbose', False)))

    def do_deactivate(self):
        try:
            if getattr(self, '_menu_id', None):
                self.controller.disconnect(self._menu_id)
            if getattr(self, '_add_id', None):
                self.controller.disconnect(self._add_id)
            if self._config_monitor is not None:
                self._config_monitor.cancel()
            if getattr(self, '_config_debounce', None):
                try:
                    GLib.source_remove(self._config_debounce)
                except Exception:
                    pass
            log('deactivated')
        except Exception as e:
            log('deactivate error: %s' % e)

    def do_update_state(self):
        pass

    # ------------------------------------------------------------------

    def _watch_config(self):
        try:
            gfile = Gio.File.new_for_path(CONFIG_PATH)
            self._config_monitor = gfile.monitor_file(
                Gio.FileMonitorFlags.NONE, None)
            self._config_monitor.connect('changed', self._on_config_changed)
        except GLib.Error as e:
            log('cannot watch config file: %s' % e)

    def _on_config_changed(self, *args):
        # una sola escritura puede generar varios eventos 'changed':
        # debounce para no repetir el trabajo (la purga es cara)
        if self._config_debounce is not None:
            try:
                GLib.source_remove(self._config_debounce)
            except Exception:
                pass
        self._config_debounce = GLib.timeout_add(400, self._reload_config)

    def _reload_config(self):
        self._config_debounce = None
        self.config = load_config()
        log('config reloaded (rules=%d)' % len(self.config.get('rules', [])))
        if not self.config.get('enabled', True):
            return False
        try:
            menu = self.controller.get_recent_menu()
            if menu is not None:
                self._process_menu(menu)
        except Exception as e:
            log('could not reprocess menu: %s' % e)
        self._purge_existing()
        return False

    def _on_menu_changed(self, controller, menu):
        if not self.config.get('enabled', True):
            return
        try:
            self._process_menu(menu)
        except Exception as e:
            log('menu processing error: %s' % e)

    # ------------------------------------------------------------------
    # Acción 'block': el item no se queda en el historial
    # ------------------------------------------------------------------

    def _on_add_item(self, controller, item):
        if not self.config.get('enabled', True):
            return
        try:
            text = item.get_text() or ''
            rule = find_first_match(text, self.config)
            if rule is None:
                return
            if str(rule.get('action') or '').lower() != 'block':
                return

            extracted = extract_url(text)
            host = extracted[0] if extracted else '?'
            # sin el contenido del item: el log no debe filtrar secretos
            log('BLOCK: item de %s eliminado del historial' % host)

            def _removed(source, res):
                try:
                    finish = getattr(controller, 'remove_item_finish', None)
                    if finish is not None:
                        finish(res)
                except Exception as e:
                    log('remove_item error: %s' % e)

            controller.remove_item(item, _removed)
        except Exception as e:
            log('on-add-item error: %s' % e)

    # ------------------------------------------------------------------
    # Purga de items ya existentes que matcheen reglas 'block': los
    # nuevos los atrapa on-add-item; esto cubre el historial anterior a
    # la activación y los cambios de reglas en caliente.
    # ------------------------------------------------------------------

    def _purge_existing(self):
        if not self.config.get('enabled', True):
            return

        def _cb(source, res):
            try:
                items = self.controller.get_recent_items_finish(res)
            except Exception as e:
                log('purge: get_recent_items_finish error: %s' % e)
                return
            purged = 0
            for item in (items or []):
                try:
                    text = item.get_text() or ''
                except Exception:
                    continue
                rule = find_first_match(text, self.config)
                if rule is None:
                    continue
                if str(rule.get('action') or '').lower() != 'block':
                    continue
                extracted = extract_url(text)
                host = extracted[0] if extracted else '?'
                # sin el contenido del item: el log no debe filtrar secretos
                log('PURGE: item existente de %s eliminado (regla block)'
                    % host)

                def _removed(s, r):
                    try:
                        finish = getattr(
                            self.controller, 'remove_item_finish', None)
                        if finish is not None:
                            finish(r)
                    except Exception as e:
                        log('purge: remove_item error: %s' % e)

                try:
                    self.controller.remove_item(item, _removed)
                    purged += 1
                except Exception as e:
                    log('purge: could not remove item: %s' % e)
            if purged:
                log('PURGE: %d item(s) del historial eliminados' % purged)

        try:
            self.controller.get_recent_items(
                None, Diodon.ClipboardTimerange.ALL, None, _cb)
        except Exception as e:
            log('purge: get_recent_items error: %s' % e)

    # ------------------------------------------------------------------

    def _process_menu(self, menu):
        hidden = 0
        masked = 0
        colored = 0
        to_remove = []
        diagnostics = []

        for child in menu.get_children():
            label = find_label(child)
            if label is None:
                if self.config.get('verbose'):
                    diagnostics.append(describe_widget(child))
                continue
            try:
                text = label.get_text() or ''
            except Exception:
                continue
            rule = find_first_match(text, self.config)
            if rule is None:
                continue

            action = str(rule.get('action') or 'color').lower()
            if action in ('hide', 'block'):
                to_remove.append(child)
                hidden += 1
                log('hidden item (action=%s)' % action,
                    debug=True, config=self.config)
                continue

            if action == 'mask':
                label.set_text(mask_text(text, self.config))
                masked += 1
                log('masked item: %r -> %r' % (text[:60], mask_text(text, self.config)),
                    debug=True, config=self.config)

            color = rule.get('color')
            if color:
                rgba = parse_color(color)
                if rgba is not None:
                    try:
                        label.override_color(Gtk.StateFlags.NORMAL, rgba)
                        colored += 1
                    except Exception as e:
                        log('could not colorize: %s' % e)

        for child in to_remove:
            try:
                menu.remove(child)
            except Exception as e:
                log('could not remove item: %s' % e)

        if self.config.get('verbose'):
            log('menu processed: hidden=%d masked=%d colored=%d' % (
                hidden, masked, colored))
            if diagnostics:
                log('widgets without label: %s' % '; '.join(diagnostics))
            self._dump_menu(menu)

    def _dump_menu(self, menu):
        lines = []
        for i, child in enumerate(menu.get_children()):
            label = find_label(child)
            text = None
            if label is not None:
                try:
                    text = label.get_text()
                except Exception:
                    pass
            lines.append('  [%d] %s label=%r' % (
                i, describe_widget(child), text))
        log('menu state after processing:\n' + '\n'.join(lines))