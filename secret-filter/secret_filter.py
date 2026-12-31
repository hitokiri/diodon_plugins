# -*- coding: utf-8 -*-
"""
Secret Filter — plugin para Diodon.

Detecta secretos en el texto del portapapeles (claves de API, tokens,
contraseñas, claves privadas, JWTs, URLs con credenciales...) y aplica
una acción:

  - mask:  reemplaza SOLO la porción detectada del label del menú por
           caracteres (p.ej. '••••••'), conservando el resto del texto.
           La detección usa el texto COMPLETO del item (el label de
           Diodon viene truncado a ~50 chars), así que también oculta
           secretos que quedan más allá del punto de truncado.
           Al hacer clic se pega el contenido real.
  - block: el item no se queda en el historial (se elimina al llegar) y
           se envía una notificación de escritorio.

Los patrones builtin se pueden desactivar por nombre y agregar patrones
propíos (regex de Python).

Config: ~/.config/diodon/secret-filter.json (se crea sola)
Logs:   ~/.local/state/diodon/secret-filter.log
"""

import gi

gi.require_version('Diodon', '1.0')
gi.require_version('Gtk', '3.0')
gi.require_version('Peas', '1.0')
from gi.repository import GObject, Peas, Diodon, GLib, Gio, Gtk  # noqa: E402

import json
import os
import re
import time

CONFIG_DIR = os.path.join(
    os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')),
    'diodon')
CONFIG_PATH = os.path.join(CONFIG_DIR, 'secret-filter.json')

STATE_DIR = os.path.join(
    os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state')),
    'diodon')
LOG_PATH = os.path.join(STATE_DIR, 'secret-filter.log')

# (nombre, regex) — patrones de alta confianza primero
BUILTIN_PATTERNS = [
    ('aws-access-key', r'\b(AKIA[0-9A-Z]{16})\b'),
    ('github-token', r'\b(gh[pousr]_[A-Za-z0-9]{36,})\b'),
    ('gitlab-token', r'\b(glpat-[A-Za-z0-9_\-]{20,})\b'),
    ('slack-token', r'\b(xox[baprs]-[A-Za-z0-9\-]{10,})\b'),
    ('stripe-secret-key', r'\b(sk_(?:live|test)_[A-Za-z0-9]{20,})\b'),
    ('jwt', r'\b(eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,})\b'),
    ('private-key', r'-----BEGIN\s?(?:RSA|EC|DSA|OPENSSH|PGP)?\s?PRIVATE KEY(?: BLOCK)?-----'),
    ('url-with-credentials', r'\b[a-z][a-z0-9+.\-]*://[^:\s/]+:[^@\s/]+@'),
    ('password-assignment',
     r'(?i)\b(?:password|passwd|pwd|contrase(?:ñ|n)a|secret)'
     r'\s*[=:]\s*(?:"[^"\n]*"|\'[^\'\n]*\'|[^\s;&]{4,})'),
    ('api-key-assignment',
     r'(?i)\b(?:api[_-]?(?:key|token)|access[_-]?token|auth[_-]?token)'
     r'\s*[=:]\s*(?:"[^"\n]*"|\'[^\'\n]*\'|[A-Za-z0-9_\-]{12,})'),
]

DEFAULT_CONFIG = {
    'enabled': True,
    'action': 'mask',
    'use_builtin_patterns': True,
    'extra_patterns': [],
    'disabled_patterns': [],
    'mask_char': '•',
    'notify': True,
    'verbose': False,
}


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


def build_patterns(config):
    """Lista de (nombre, regex compilado) según la configuración."""
    disabled = set(config.get('disabled_patterns', []))
    patterns = []
    if config.get('use_builtin_patterns', True):
        patterns.extend(
            (name, rx) for name, rx in BUILTIN_PATTERNS
            if name not in disabled)
    for i, rx_str in enumerate(config.get('extra_patterns', [])):
        if not isinstance(rx_str, str) or not rx_str:
            continue
        name = 'extra-%d' % i
        try:
            patterns.append((name, re.compile(rx_str)))
        except re.error as e:
            log('invalid extra_patterns[%d]: %s' % (i, e))
    return [(name, re.compile(rx) if isinstance(rx, str) else rx)
            for name, rx in patterns]


def find_matches(text, patterns):
    """Nombres de los patrones que matchean el texto."""
    matched = []
    for name, rx in patterns:
        try:
            if rx.search(text):
                matched.append(name)
        except Exception:
            pass
    return matched


def apply_mask(text, patterns, mask_char, mask_len=6):
    """Reemplaza cada porción detectada por mask_char*mask_len."""
    matched = []
    replacement = mask_char * mask_len
    for name, rx in patterns:
        try:
            text, n = rx.subn(replacement, text)
            if n:
                matched.append(name)
        except Exception:
            pass
    return text, matched


def mask_truncated(label_text, full_text, patterns, mask_char, mask_len=6):
    """Enmascara en el label la porción visible de los secretos del texto
    completo. El label de Diodon es un prefijo del texto completo (más
    '...' si fue truncado), así que un secreto puede quedar a medio
    mostrar; aquí se detecta sobre full_text y se enmascara solo lo
    visible.

    Devuelve (new_label_or_None, nombres_de_patrones):
      - ([], []): nada detectado en full_text
      - (None, nombres): detectado, pero el mapeo label↔full_text no es
        fiable o el secreto queda más allá del truncado (nada visible).
    """
    names = []
    for name, rx in patterns:
        try:
            if rx.search(full_text):
                names.append(name)
        except Exception:
            pass
    if not names:
        return None, []

    core = label_text
    truncated = False
    if core.endswith('...'):
        core = core[:-3]
        truncated = True
    if not core or not full_text.startswith(core):
        # el label no parece ser prefijo del texto completo: mapeo poco
        # fiable, dejar que el llamador caiga al fallback de solo-label
        return None, names

    vis = len(core)
    spans = []
    for name, rx in patterns:
        try:
            for m in rx.finditer(full_text):
                if m.start() < vis:
                    spans.append((m.start(), m.end()))
        except Exception:
            pass
    if not spans:
        return None, names  # secreto entero más allá del truncado

    spans.sort()
    out = []
    pos = 0
    for s, e in spans:
        vs = max(s, pos)
        ve = min(e, vis)
        if ve <= vs:
            continue
        out.append(core[pos:vs])
        out.append(mask_char * mask_len)
        pos = ve
    out.append(core[pos:])
    new_label = ''.join(out)
    if truncated:
        new_label += '...'
    return new_label, names


# ----------------------------------------------------------------------
# Búsqueda del label dentro de un menu item (misma técnica que url-guard:
# Diodon.ClipboardMenuItem no está en el typelib)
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
    try:
        gtype = widget.get_type().name()
    except Exception:
        gtype = '?'
    return 'py=%s gtype=%s' % (type(widget).__name__, gtype)


# ----------------------------------------------------------------------
# Plugin
# ----------------------------------------------------------------------

class SecretFilterPlugin(GObject.Object, Peas.Activatable):
    """Detecta y protege secretos en el historial de Diodon."""

    __gtype_name__ = 'SecretFilterPlugin'

    object = GObject.Property(type=GObject.Object)

    def do_activate(self):
        self.config = load_config()
        self.controller = self.object
        self._config_monitor = None
        self._config_debounce = None
        self._patterns = build_patterns(self.config)

        self._menu_id = self.controller.connect(
            'on-recent-menu-changed', self._on_menu_changed)
        self._add_id = self.controller.connect(
            'on-add-item', self._on_add_item)

        self._watch_config()

        try:
            self._process_menu_async(self.controller.get_recent_menu())
        except Exception as e:
            log('could not process initial menu: %s' % e)

        log('activated (action=%s, patterns=%d)' % (
            self.config.get('action'), len(self._patterns)))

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
        # debounce para no repetir el procesamiento del menú
        if self._config_debounce is not None:
            try:
                GLib.source_remove(self._config_debounce)
            except Exception:
                pass
        self._config_debounce = GLib.timeout_add(400, self._reload_config)

    def _reload_config(self):
        self._config_debounce = None
        self.config = load_config()
        self._patterns = build_patterns(self.config)
        log('config reloaded (action=%s, patterns=%d)' % (
            self.config.get('action'), len(self._patterns)))
        if not self.config.get('enabled', True):
            return False
        try:
            self._process_menu_async(self.controller.get_recent_menu())
        except Exception as e:
            log('could not reprocess menu: %s' % e)
        return False

    def _on_menu_changed(self, controller, menu):
        if not self.config.get('enabled', True):
            return
        self._process_menu_async(menu)

    # ------------------------------------------------------------------

    def _process_menu_async(self, menu):
        """Obtiene los items reales del historial (texto completo) y
        procesa el menú con ellos. El label que muestra Diodon viene
        truncado, así que la detección fiable exige el texto completo."""
        if menu is None:
            return

        def _cb(source, res):
            items = None
            try:
                items = self.controller.get_recent_items_finish(res)
            except Exception as e:
                log('get_recent_items_finish error: %s' % e)
            try:
                self._process_menu(menu, items)
            except Exception as e:
                log('menu processing error: %s' % e)

        try:
            self.controller.get_recent_items(
                None, Diodon.ClipboardTimerange.ALL, None, _cb)
        except Exception as e:
            log('get_recent_items error: %s' % e)
            try:
                self._process_menu(menu, None)
            except Exception as e2:
                log('menu processing error: %s' % e2)

    # ------------------------------------------------------------------

    def _process_menu(self, menu, items=None):
        action = str(self.config.get('action', 'mask')).lower()
        mask_char = self.config.get('mask_char', '•')
        children = list(menu.get_children())

        # los hijos del menú son items de portapapeles en orden de
        # recencia, igual que la lista de items del historial; los
        # elementos estáticos (Clear/Preferences/Quit) y separadores se
        # identifican por su clase
        clip_pos = {}
        j = 0
        for i, child in enumerate(children):
            if type(child).__name__ == 'DiodonClipboardMenuItem':
                clip_pos[i] = j
                j += 1
        n_items = len(items) if items is not None else 0
        # mapea cada item del menú con el texto completo de su item de
        # historial. El mapeo posicional es la vía rápida (menú e
        # historial comparten orden de recencia), pero el menú puede
        # omitir items (deshidratación, filtros...): si el label no es
        # prefijo del texto posicional, se busca entre los restantes.
        mapping = {}
        if items is not None:
            used = set()

            def _core(child):
                label = find_label(child)
                if label is None:
                    return ''
                try:
                    text = label.get_text() or ''
                except Exception:
                    return ''
                if text.endswith('...'):
                    text = text[:-3]
                return text

            def _full(j):
                try:
                    return items[j].get_text() or ''
                except Exception:
                    return ''

            for i in sorted(clip_pos):
                j = clip_pos[i]
                core = _core(children[i])
                if j < n_items and core:
                    full = _full(j)
                    if full.startswith(core):
                        mapping[i] = full
                        used.add(j)
            for i in sorted(clip_pos):
                if i in mapping:
                    continue
                core = _core(children[i])
                if not core:
                    continue
                for j in range(n_items):
                    if j in used:
                        continue
                    full = _full(j)
                    if full.startswith(core):
                        mapping[i] = full
                        used.add(j)
                        break

        masked = 0
        hidden = 0
        to_remove = []

        for i, child in enumerate(children):
            label = find_label(child)
            if label is None:
                continue
            try:
                text = label.get_text() or ''
            except Exception:
                continue
            if not text:
                continue

            # texto completo del item subyacente (si el mapeo es fiable)
            full_text = mapping.get(i)

            if action == 'block':
                source = full_text if full_text else text
                matched = find_matches(source, self._patterns)
                if matched:
                    to_remove.append(child)
                    hidden += 1
                    log('menu: item oculto (bloqueaba), patrones=%s' % matched,
                        debug=True, config=self.config)
            else:
                matched = []
                new_text = None
                if full_text is not None:
                    new_text, matched = mask_truncated(
                        text, full_text, self._patterns, mask_char)
                if not matched:
                    # fallback: solo el label (puede estar truncado)
                    matched = find_matches(text, self._patterns)
                    if matched:
                        new_text, _ = apply_mask(text, self._patterns,
                                                 mask_char)
                if matched:
                    if new_text is not None and new_text != text:
                        label.set_text(new_text)
                        masked += 1
                        log('menu: item enmascarado, patrones=%s' % matched,
                            debug=True, config=self.config)
                    else:
                        log('menu: secreto detectado pero no visible en el '
                            'label (truncado), patrones=%s' % matched,
                            debug=True, config=self.config)

        for child in to_remove:
            try:
                menu.remove(child)
            except Exception as e:
                log('could not remove item: %s' % e)

        if self.config.get('verbose'):
            log('menu processed: masked=%d hidden=%d' % (masked, hidden))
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

    # ------------------------------------------------------------------
    # Acción 'block': el item no se queda en el historial
    # ------------------------------------------------------------------

    def _on_add_item(self, controller, item):
        if not self.config.get('enabled', True):
            return
        if str(self.config.get('action', 'mask')).lower() != 'block':
            return
        try:
            text = item.get_text() or ''
            matched = find_matches(text, self._patterns)
            if not matched:
                return

            log('BLOCK: secreto detectado (patrones=%s) — item eliminado '
                'del historial' % matched)

            def _removed(source, res):
                try:
                    finish = getattr(controller, 'remove_item_finish', None)
                    if finish is not None:
                        finish(res)
                except Exception as e:
                    log('remove_item error: %s' % e)

            controller.remove_item(item, _removed)

            if self.config.get('notify', True):
                self._notify(
                    'Secreto bloqueado',
                    'Se eliminó del historial un item con posible secreto '
                    '(%s)' % ', '.join(matched))
        except Exception as e:
            log('on-add-item error: %s' % e)

    def _notify(self, title, body):
        try:
            app = Gio.Application.get_default()
            if app is None:
                return
            notification = Gio.Notification.new(title)
            notification.set_body(body)
            app.send_notification('diodon-secret-filter', notification)
        except Exception as e:
            log('notify error: %s' % e)