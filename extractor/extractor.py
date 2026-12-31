# -*- coding: utf-8 -*-
"""
Extractor — plugin para Diodon.

Al copiar texto, extrae de él datos estructurados (emails, URLs, IPv4 y
teléfonos) y agrega cada valor único como un item nuevo del historial de
Diodon (origin `extractor`), para poder pegarlos desde el menú sin
tenerlos que seleccionar del texto original.

Deduplicación: un valor no se vuelve a agregar dentro de `dedup_seconds`
(default 300). Los items con origin `extractor` no se reprocesan
(anti-loop). El log no registra contenido, solo conteos.

Logs: ~/.local/state/diodon/extractor.log
"""

import gi

gi.require_version('Diodon', '1.0')
gi.require_version('Gtk', '3.0')
gi.require_version('Peas', '1.0')
gi.require_version('PeasGtk', '1.0')
from gi.repository import GObject, Peas, PeasGtk, Diodon, GLib, Gio, Gtk  # noqa: E402

import json
import os
import re
import sys
import time

# diodon_common vive en la raíz de plugins (install.sh lo copia ahí)
sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from diodon_common import make_debounced_callback  # noqa: E402

CONFIG_DIR = os.path.join(
    os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')),
    'diodon')
CONFIG_PATH = os.path.join(CONFIG_DIR, 'extractor.json')

STATE_DIR = os.path.join(
    os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state')),
    'diodon')
LOG_PATH = os.path.join(STATE_DIR, 'extractor.log')

ORIGIN_MARKER = 'extractor'

DEFAULT_CONFIG = {
    'enabled': True,
    'extract_emails': True,
    'extract_urls': True,
    'extract_ips': True,
    'extract_phones': True,
    'dedup_seconds': 300,
    'max_per_item': 20,
    'verbose': False,
}

EMAIL_RE = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
URL_RE = re.compile(r'https?://[^\s<>"\'()\[\]]+')
IPV4_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
PHONE_RE = re.compile(
    r'(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?)?\d(?:[\s.-]?\d){7,14}')


def log(msg):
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
    """Carga la configuración; si no existe, la crea con valores por defecto."""
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            user_cfg = json.load(f)
        if isinstance(user_cfg, dict):
            cfg.update(user_cfg)
    except FileNotFoundError:
        save_config(cfg)
    except (OSError, ValueError) as e:
        log('config unreadable (%s); using defaults' % e)
    return cfg


def _valid_ipv4(value):
    try:
        return all(0 <= int(part) <= 255 for part in value.split('.'))
    except ValueError:
        return False


def _valid_phone(value):
    digits = re.sub(r'\D', '', value)
    if not 9 <= len(digits) <= 15:
        return False
    if value.startswith('+'):
        return True
    # sin '+' solo aceptamos números con separadores o de 9+ dígitos
    # seguidos, para no tragar fechas (2026-12-30) ni versiones (1.2.3)
    return bool(re.search(r'[\s.-]', value)) or len(digits) >= 9


def extract_values(text, cfg):
    """Valores únicos encontrados, en orden url, email, ip, teléfono."""
    found = []
    seen = set()

    def add(kind, value):
        value = value.rstrip('.,;:')
        if not value or value in seen:
            return
        seen.add(value)
        found.append((kind, value))

    if cfg.get('extract_urls', True):
        for match in URL_RE.findall(text):
            add('url', match)
    if cfg.get('extract_emails', True):
        for match in EMAIL_RE.findall(text):
            add('email', match)
    if cfg.get('extract_ips', True):
        for match in IPV4_RE.findall(text):
            if _valid_ipv4(match):
                add('ip', match)
    if cfg.get('extract_phones', True):
        # las IPv4 ya se extrajeron aparte: fuera del matcheo de teléfonos
        text_no_ip = IPV4_RE.sub(' ', text)
        for match in PHONE_RE.findall(text_no_ip):
            if _valid_phone(match):
                add('phone', match.strip())
    return found[:max(1, int(cfg.get('max_per_item', 20)))]


# ----------------------------------------------------------------------
# Plugin
# ----------------------------------------------------------------------

class ExtractorPlugin(
        GObject.Object, Peas.Activatable, PeasGtk.Configurable):
    """Agrega emails/URLs/IPs/teléfonos detectados como items nuevos."""

    __gtype_name__ = 'ExtractorPlugin'

    object = GObject.Property(type=GObject.Object)

    def do_activate(self):
        self.config = load_config()
        self.controller = self.object
        self._recent = {}
        self._config_monitor = None
        self._add_item_id = self.controller.connect(
            'on-add-item', self._on_add_item)
        self._config_debounce_cb = make_debounced_callback(
            self._reload_config)
        self._watch_config()
        log('activated (enabled=%s)' % self.config.get('enabled'))

    def do_deactivate(self):
        try:
            if self._add_item_id is not None:
                self.controller.disconnect(self._add_item_id)
                self._add_item_id = None
            if self._config_monitor is not None:
                self._config_monitor.cancel()
                self._config_monitor = None
            self._config_debounce_cb.cancel()
            log('deactivated')
        except Exception as e:
            log('deactivate error: %s' % e)

    def do_update_state(self):
        pass

    # ------------------------------------------------------------------
    # Extracción automática
    # ------------------------------------------------------------------

    def _on_add_item(self, controller, item):
        try:
            if not self.config.get('enabled', True):
                return
            # no reprocesar lo que nosotros mismos agregamos (anti-loop)
            if item.get_origin() == ORIGIN_MARKER:
                return
            text = item.get_text()
            if not text:
                return
            values = extract_values(text, self.config)
            if not values:
                return

            now = time.time()
            dedup = float(self.config.get('dedup_seconds', 300))
            self._recent = {value: stamp for value, stamp
                            in self._recent.items() if now - stamp < dedup}
            pending = []
            for _kind, value in values:
                if value in self._recent:
                    continue
                self._recent[value] = now
                pending.append(value)
            if pending and self.config.get('verbose', False):
                log('extracted %d value(s)' % len(pending))
            if pending:
                # agregar en cadena: llamar add_text_item en paralelo hace
                # que Diodon descarte items (race en el controller)
                self._add_next(pending)
        except Exception as e:
            log('on-add-item error: %s' % e)

    def _add_next(self, pending):
        """Agrega un valor y encola el siguiente al terminar (orden serial)."""
        if not pending:
            return
        value = pending.pop(0)

        def _done(source, res):
            try:
                self.controller.add_text_item_finish(res)
            except Exception as e:
                log('add_text_item_finish error: %s' % e)
            GLib.idle_add(self._add_next, pending)
            return False

        try:
            self.controller.add_text_item(
                Diodon.ClipboardType.CLIPBOARD, value, ORIGIN_MARKER, _done)
        except Exception as e:
            log('add_text_item error: %s' % e)
            GLib.idle_add(self._add_next, pending)

    # ------------------------------------------------------------------
    # Config con recarga en caliente (debounce compartido)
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
        self.config = load_config()
        log('config reloaded')

    def _cfg_changed(self, key, value):
        if getattr(self, '_loading', False):
            return
        cfg = load_config()
        cfg[key] = value
        save_config(cfg)

    # ------------------------------------------------------------------
    # UI de configuración: Preferences -> Plugins -> Extractor ->
    # Preferences (PeasGtk.Configurable). Aplicación instantánea.
    # ------------------------------------------------------------------

    def do_create_configure_widget(self):
        # libpeas puede crear el widget antes de do_activate: no tocar
        # self.config aquí, leer siempre del archivo
        cfg = load_config()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(12)

        grid = Gtk.Grid(column_spacing=16, row_spacing=6)
        self._chk_enabled = Gtk.CheckButton(label='Activar plugin')
        self._chk_verbose = Gtk.CheckButton(label='Log detallado')
        self._chk_urls = Gtk.CheckButton(label='URLs')
        self._chk_emails = Gtk.CheckButton(label='Emails')
        self._chk_ips = Gtk.CheckButton(label='IPs')
        self._chk_phones = Gtk.CheckButton(label='Teléfonos')
        grid.attach(self._chk_enabled, 0, 0, 1, 1)
        grid.attach(self._chk_verbose, 1, 0, 1, 1)
        grid.attach(self._chk_urls, 0, 1, 1, 1)
        grid.attach(self._chk_emails, 1, 1, 1, 1)
        grid.attach(self._chk_ips, 2, 1, 1, 1)
        grid.attach(self._chk_phones, 3, 1, 1, 1)
        for chk, key in (
                (self._chk_enabled, 'enabled'),
                (self._chk_verbose, 'verbose'),
                (self._chk_urls, 'extract_urls'),
                (self._chk_emails, 'extract_emails'),
                (self._chk_ips, 'extract_ips'),
                (self._chk_phones, 'extract_phones')):
            chk.connect(
                'toggled', lambda c, k=key: self._cfg_changed(k, c.get_active()))

        self._spins = {}
        row = 2
        for key, label_text, lo, hi in (
                ('dedup_seconds', 'Dedup (segundos)', 0, 86400),
                ('max_per_item', 'Máx. por item', 1, 200)):
            grid.attach(Gtk.Label(label=label_text + ':'), 0, row, 2, 1)
            spin = Gtk.SpinButton(
                adjustment=Gtk.Adjustment(
                    value=DEFAULT_CONFIG[key], lower=lo, upper=hi,
                    step_increment=1, page_increment=10))
            spin.set_value(float(cfg.get(key, DEFAULT_CONFIG[key])))
            spin.connect('value-changed',
                         lambda s, k=key: self._cfg_changed(k, s.get_value_as_int()))
            self._spins[key] = spin
            grid.attach(spin, 2, row, 2, 1)
            row += 1

        box.pack_start(grid, True, True, 0)

        self._loading = True
        try:
            cfg = load_config()
            self._chk_enabled.set_active(cfg.get('enabled', True))
            self._chk_verbose.set_active(cfg.get('verbose', False))
            self._chk_urls.set_active(cfg.get('extract_urls', True))
            self._chk_emails.set_active(cfg.get('extract_emails', True))
            self._chk_ips.set_active(cfg.get('extract_ips', True))
            self._chk_phones.set_active(cfg.get('extract_phones', True))
        finally:
            self._loading = False

        box.show_all()
        return box