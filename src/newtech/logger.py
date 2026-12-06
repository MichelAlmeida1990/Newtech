import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from .config import settings

log_dir = Path(settings.ROOT) / 'logs'
log_dir.mkdir(exist_ok=True)

file_handler = RotatingFileHandler(log_dir / 'newtech.log', maxBytes=5_000_000, backupCount=5)
file_handler.setLevel(logging.DEBUG)
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s %(levelname)s [%(name)s] %(message)s')
file_handler.setFormatter(formatter)
console_handler.setFormatter(formatter)

log = logging.getLogger('newtech')
log.setLevel(logging.DEBUG)
log.addHandler(file_handler)
log.addHandler(console_handler)