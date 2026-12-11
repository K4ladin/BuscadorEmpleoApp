import os
import sys
import logging

# Detecta si corre como ejecutable (.exe) o como script (.py)
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Configuración de logs globales
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("buscador_empleo")

# Rutas y constantes globales del motor
CARPETA_PERFIL = os.path.join(BASE_DIR, "perfil")
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")
MODELO_GEMINI = "gemini-3.5-flash-lite"

# Permisos OAuth necesarios para Gmail y Google Sheets
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/spreadsheets"
]