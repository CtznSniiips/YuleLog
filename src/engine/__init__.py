"""YuleLog stream engine.

Everything in this package runs without Django so it can be used both by the
stream worker process (``worker.py``) and by the plugin process when it builds
library catalogs for the settings page. Only the Python standard library,
Pillow and (optionally) numpy are used.
"""
