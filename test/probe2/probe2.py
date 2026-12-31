# -*- coding: utf-8 -*-
"""Sonda 2: localiza dónde crashea el intérprete embebido."""

import gi

def L(m):
    with open('/tmp/probe.log', 'a', encoding='utf-8') as f:
        f.write(m + '\n')

L('P2: imports start')
gi.require_version('Peas', '1.0')
gi.require_version('Diodon', '1.0')
L('P2: require_version done')
from gi.repository import GObject, Peas, Diodon, GLib, Gio  # noqa: E402
L('P2: repository import done, Controller=%r' % (Diodon.Controller,))
import json  # noqa: E402
import os  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402
import urllib.error  # noqa: E402
L('P2: stdlib imports done')


class Probe2Plugin(GObject.Object, Peas.Activatable):
    __gtype_name__ = 'Probe2Plugin'

    object = GObject.Property(type=GObject.Object)

    def do_activate(self):
        L('P2: activate start, object=%r' % (self.object,))
        self.controller = self.object
        self._id = self.controller.connect('on-add-item', self._on_add)
        L('P2: signal connected')
        self.controller.add_command_line_action(
            'probe2-cmd', 'probe command', self._on_cmd)
        L('P2: command action added')

    def _on_add(self, controller, item):
        L('P2: on-add-item fired: %r' % (item,))

    def _on_cmd(self, params):
        L('P2: command fired: %r' % (params,))

    def do_deactivate(self):
        pass

    def do_update_state(self):
        pass


L('P2: module loaded')