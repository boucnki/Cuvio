"""Shared test setup: Qt settings go to a throw-away folder (V0.6.0).

The export window remembers the last preset in QSettings; tests must never
read a choice saved by another test (or by the developer's own Cuvio).
"""
import tempfile

from PySide6.QtCore import QSettings

_SETTINGS_DIR = tempfile.mkdtemp(prefix="cutdeck_test_settings_")
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, _SETTINGS_DIR)
