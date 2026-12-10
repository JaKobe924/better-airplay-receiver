"""
Test setup.

The unit tests (test_shairport.py) need only the standard library. The integration tests
boot a real Music Assistant in dev mode that loads the providers of this repository; they
run only when Music Assistant is installed in the active environment.
"""

import importlib.util

if importlib.util.find_spec("music_assistant") is not None:
    pytest_plugins = ["music_assistant.testing"]
else:
    collect_ignore = ["integration"]
