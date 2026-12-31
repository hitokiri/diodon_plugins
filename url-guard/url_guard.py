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
gi.require_version('Pango', '1.0')
gi.require_version('Peas', '1.0')
gi.require_version('PeasGtk', '1.0')
from gi.repository import (  # noqa: E402
    GObject, Peas, PeasGtk, Diodon, GLib, Gio, Gtk, Gdk, Pango)

import fnmatch
import json
import os
import re
import sys
import time
from urllib.parse import urlparse

# diodon_common vive en la raíz de plugins (install.sh lo copia ahí)
sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from diodon_common import make_debounced_callback, register_cli_action  # noqa: E402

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
# dominios escritos "en crudo" (tests.github.com, sin esquema)
BARE_DOMAIN_RE = re.compile(
    r'\b(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+'
    r'[a-zA-Z]{2,}(?:/[^\s<>"\']*)?')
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


def save_config(cfg):
    """Escribe la config; el FileMonitor la recarga en caliente."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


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
    if pattern.startswith('*.'):
        pattern = pattern[2:].lstrip('.')
    if not pattern:
        return False
    base = _strip_www(pattern)
    host_n = _strip_www(host)
    # 'dominio' y '*.dominio' cubren el dominio y sus subdominios
    # (tests.github.com matchea la regla 'github.com')
    return host_n == base or host_n.endswith('.' + base)


def _split_pattern(pattern):
    """'dominio/ruta*' -> ('dominio', 'ruta*'); sin ruta -> (dominio, None)."""
    pattern = pattern.strip()
    if '/' in pattern:
        host_part, path_part = pattern.split('/', 1)
        return host_part.strip(), path_part.strip().lstrip('/')
    return pattern, None


def _domain_candidates(text):
    """(host, path, raw) de URLs con esquema y de dominios en crudo."""
    candidates = []
    extracted = extract_url(text)
    if extracted is not None:
        candidates.append(extracted)
    for m in BARE_DOMAIN_RE.finditer(text):
        raw = m.group(0).rstrip('.,;')
        head, _, path = raw.partition('/')
        candidates.append((head.lower(), ('/' + path) if path else '', raw))
    return candidates


def url_matches(text, pattern, case_sensitive=False):
    """Match de un patrón contra los dominios/URLs del texto.

    Formatos de patrón:
      - 'dominio'            -> dominio y subdominios
      - '*.dominio'          -> idem (alias explícito)
      - 'dominio/ruta*'      -> hostname + glob sobre la ruta
      - '*.dominio/ruta*'    -> wildcard de dominio + glob de ruta

    Los dominios en crudo (sin esquema) también cuentan.
    """
    host_pat, path_pat = _split_pattern(pattern)
    if not host_pat:
        return False
    for host, path, _raw in _domain_candidates(text):
        if not domain_matches(host, host_pat, case_sensitive):
            continue
        if path_pat is None:
            return True
        p = path.lstrip('/')
        q = path_pat
        if not case_sensitive:
            p, q = p.lower(), q.lower()
        if fnmatch.fnmatch(p, q):
            return True
    return False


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

class UrlGuardPlugin(GObject.Object, Peas.Activatable, PeasGtk.Configurable):
    """Aplica reglas de ocultar/enmascarar/colorear al menú de Diodon."""

    __gtype_name__ = 'UrlGuardPlugin'

    object = GObject.Property(type=GObject.Object)

    def do_activate(self):
        self.config = load_config()
        self.controller = self.object
        self._config_monitor = None
        self._config_debounce_cb = make_debounced_callback(
            self._reload_config)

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

        # el menú del indicador se lo pinta gnome-shell vía dbusmenu, que
        # no soporta color por item; este comando abre el menú propio de
        # Diodon (GtkMenu), donde mask/color/hide sí se ven. Asignable a
        # un atajo en Configuración -> Teclado -> Atajos personalizados
        self._showmenu_action = register_cli_action(
            self.controller, 'showmenu', self._on_showmenu,
            'Show Diodon recent menu (with url-guard styling)', log)

        # Diodon carga historial y menú de forma asíncrona al arrancar:
        # al activar pueden no existir todavía (y el emit del menú de
        # arranque ocurre antes de que el plugin esté activo). Se
        # reintenta tras un momento para no dejar el menú sin procesar.
        GLib.timeout_add(1500, self._startup_retry)

        # red de seguridad: algunos rebuilds del menú no alcanzan al
        # plugin por la señal; detectar objetos de menú nuevos cada
        # segundo y procesarlos (el hook 'show' los cubre al pintar)
        self._poll_id = GLib.timeout_add(1000, self._poll_menu)

    def _on_showmenu(self, action, parameter):
        try:
            self.controller.show_history()
        except Exception as e:
            log('showmenu error: %s' % e)

    def _poll_menu(self):
        try:
            menu = self.controller.get_recent_menu()
            if menu is not None and menu is not getattr(
                    self, '_last_processed_menu', None):
                self._process_menu(menu)
        except Exception as e:
            log('poll error: %s' % e)
        return True

    def _startup_retry(self):
        try:
            menu = self.controller.get_recent_menu()
            if menu is not None:
                self._process_menu(menu)
            self._purge_existing()
        except Exception as e:
            log('startup retry error: %s' % e)
        return False

    def do_deactivate(self):
        try:
            if getattr(self, '_menu_id', None):
                self.controller.disconnect(self._menu_id)
            if getattr(self, '_add_id', None):
                self.controller.disconnect(self._add_id)
            if self._config_monitor is not None:
                self._config_monitor.cancel()
            if getattr(self, '_config_debounce_cb', None) is not None:
                self._config_debounce_cb.cancel()
            if getattr(self, '_poll_id', None) is not None:
                GLib.source_remove(self._poll_id)
                self._poll_id = None
            app = Gio.Application.get_default()
            if app is not None:
                app.remove_action('showmenu')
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
            self._config_monitor.connect(
                'changed', self._config_debounce_cb)
        except GLib.Error as e:
            log('cannot watch config file: %s' % e)

    def _reload_config(self):
        # lo invoca el callback con debounce de diodon_common (una
        # escritura de config puede generar varios eventos 'changed')
        self.config = load_config()
        log('config reloaded (rules=%d)' % len(self.config.get('rules', [])))
        if self.config.get('enabled', True):
            try:
                menu = self.controller.get_recent_menu()
                if menu is not None:
                    self._process_menu(menu)
            except Exception as e:
                log('could not reprocess menu: %s' % e)
            self._purge_existing()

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
        self._last_processed_menu = menu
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
                text = label.get_text() or ''
                masked += 1
                log('masked item: %r -> %r' % (text[:60], mask_text(text, self.config)),
                    debug=True, config=self.config)

            color = rule.get('color')
            if color:
                rgba = parse_color(color)
                if rgba is not None:
                    try:
                        # markup Pango gana siempre al tema/CSS; el
                        # override_color legacy del GTK3 no se pintaba
                        hex_color = '#%02x%02x%02x' % (
                            int(rgba.red * 255), int(rgba.green * 255),
                            int(rgba.blue * 255))
                        label.set_markup(
                            '<span foreground="%s">%s</span>' % (
                                hex_color, GLib.markup_escape_text(text)))
                        colored += 1
                        log('colored item: %r' % text[:60],
                            debug=True, config=self.config)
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

        # enganchar 'show' del menú procesado: si el menú se
        # reconstruyó sin que la señal alcanzara al plugin (arranque),
        # los labels llegan crudos; se reprocesan justo antes de pintar
        if menu is not getattr(self, '_show_hooked_menu', None):
            self._show_hooked_menu = menu
            menu.connect_after('show', self._on_menu_show)

    def _on_menu_show(self, menu):
        try:
            self._process_menu(menu)
        except Exception as e:
            log('show processing error: %s' % e)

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

    # ------------------------------------------------------------------
    # UI de configuración: Preferences -> Plugins -> URL Guard ->
    # Preferences (libpeas-gtk habilita el botón cuando la clase
    # implementa PeasGtk.Configurable)
    # ------------------------------------------------------------------

    ACTIONS = ('hide', 'mask', 'color', 'block')

    def do_create_configure_widget(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(12)

        intro = Gtk.Label(label='Reglas por URL (gana la primera que coincida):')
        intro.set_xalign(0.0)
        box.pack_start(intro, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(-1, 220)
        self._rules_list = Gtk.ListBox()
        scroll.add(self._rules_list)
        box.pack_start(scroll, True, True, 0)

        add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._pattern_entry = Gtk.Entry()
        self._pattern_entry.set_placeholder_text(
            'dominio, *.dominio o dominio/ruta/*')
        self._pattern_entry.set_hexpand(True)
        self._action_combo = Gtk.ComboBoxText()
        for action in self.ACTIONS:
            self._action_combo.append_text(action)
        self._action_combo.set_active(0)
        self._color_button = Gtk.ColorButton()
        add_box.pack_start(self._pattern_entry, True, True, 0)
        add_box.pack_start(self._action_combo, False, False, 0)
        add_box.pack_start(self._color_button, False, False, 0)
        add_button = Gtk.Button(label='Agregar')
        add_button.connect('clicked', self._on_add_rule)
        add_box.pack_start(add_button, False, False, 0)
        box.pack_start(add_box, False, False, 0)

        hint = Gtk.Label(label='Los cambios se aplican al instante (hot-reload).')
        hint.set_xalign(0.0)
        box.pack_start(hint, False, False, 0)

        self._rebuild_rules_list()
        box.show_all()
        return box

    def _rebuild_rules_list(self):
        for row in self._rules_list.get_children():
            self._rules_list.remove(row)
        for i, rule in enumerate(load_config().get('rules', [])):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            pattern = Gtk.Label(label=rule.get('pattern', '?'))
            pattern.set_xalign(0.0)
            pattern.set_ellipsize(Pango.EllipsizeMode.END)
            action = Gtk.Label(label=rule.get('action', 'color'))
            remove = Gtk.Button(label='Quitar')
            remove.connect('clicked', self._on_remove_rule, i)
            row.pack_start(pattern, True, True, 0)
            row.pack_start(action, False, False, 0)
            row.pack_start(remove, False, False, 0)
            self._rules_list.add(row)
        self._rules_list.show_all()

    def _on_add_rule(self, button):
        pattern = self._pattern_entry.get_text().strip()
        if not pattern:
            return
        rule = {'pattern': pattern,
                'action': self._action_combo.get_active_text()}
        if rule['action'] == 'color':
            rgba = self._color_button.get_rgba()
            rule['color'] = '#%02x%02x%02x' % (
                int(rgba.red * 255), int(rgba.green * 255),
                int(rgba.blue * 255))
        cfg = load_config()
        cfg.setdefault('rules', []).append(rule)
        save_config(cfg)
        self._pattern_entry.set_text('')
        self._rebuild_rules_list()
        log('regla agregada desde la UI: %s (%s)' % (
            pattern, rule['action']))

    def _on_remove_rule(self, button, index):
        cfg = load_config()
        rules = cfg.get('rules', [])
        if 0 <= index < len(rules):
            removed = rules.pop(index)
            save_config(cfg)
            log('regla quitada desde la UI: %s' % removed.get('pattern'))
        self._rebuild_rules_list()