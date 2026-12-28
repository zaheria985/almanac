"""ASGI entrypoint: migrates the database, then serves.

``uvicorn almanac.main:app``
"""

import logging

from .app import create_app
from .migrate import upgrade_to_head

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

upgrade_to_head()

app = create_app()
