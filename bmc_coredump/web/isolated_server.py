"""Private dashboard instance for one unittest module, including its SQLite DB."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


def isolated_server():
    """Call from setUpModule so discovery itself never opens a dashboard DB."""
    home = tempfile.TemporaryDirectory(prefix='dashboard-test-')
    unittest.addModuleCleanup(home.cleanup)
    # server binds its paths, cipher and managers at import time. Do not reload
    # a cached module: existing references would then point at the new DB too.
    spec = importlib.util.spec_from_file_location('server', Path(__file__).with_name('server.py'))
    instance = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, BMC_DATA=home.name):
        spec.loader.exec_module(instance)
    return instance
