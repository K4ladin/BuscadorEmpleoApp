import os
import json
from dataclasses import dataclass
from dotenv import dotenv_values
from config import CARPETA_PERFIL, CREDENTIALS_FILE
from datetime import datetime

class ErrorPerfil(Exception):
    """Excepción con mensajes claros y comprensibles para errores de configuración."""
    pass


@dataclass
class Perfil:
    carpeta: str
    nombre: str
    puesto_buscado: str
    modalidad: str
    ubicacion: str
    score_minimo: int
    limite_borradores_diarios: int
    dias_max_antiguedad: int
    gmail_label: str
    spreadsheet_id: str
    sheet_name: str
    gemini_api_key: str
    perfil_maestro: str
    cv_path: str
    token_path: str

    @property
    def gmail_processed_label(self) -> str:
        return f"{self.gmail_label}/Procesadas"


def cargar_perfil(carpeta: str = CARPETA_PERFIL) -> Perfil:
    """
    Carga y valida la configuración del candidato desde la carpeta perfil/.
    Lanza ErrorPerfil con instrucciones claras si falta algún archivo o dato.
    """
    if not os.path.exists(CREDENTIALS_FILE):
        raise ErrorPerfil(
            f"Falta el archivo '{CREDENTIALS_FILE}' en la carpeta principal del programa. "
            "Descargalo desde Google Cloud Console (Credenciales OAuth de escritorio)."
        )

    if not os.path.isdir(carpeta):
        raise ErrorPerfil(
            f"No se encontró la carpeta '{carpeta}/'. "
            "Copiá la carpeta 'perfil_ejemplo', renombrala a 'perfil' y completá tus datos."
        )

    ruta_json = os.path.join(carpeta, "perfil.json")
    ruta_maestro = os.path.join(carpeta, "perfil_maestro.txt")
    ruta_env = os.path.join(carpeta, ".env")
    ruta_cv = os.path.join(carpeta, "cv.pdf")
    ruta_token = os.path.join(carpeta, "token_gmail.json")

    if not os.path.exists(ruta_json):
        raise ErrorPerfil(f"Falta el archivo 'perfil.json' dentro de '{carpeta}/'.")
    if not os.path.exists(ruta_maestro):
        raise ErrorPerfil(f"Falta el archivo 'perfil_maestro.txt' dentro de '{carpeta}/' con tu experiencia y habilidades.")
    if not os.path.exists(ruta_env):
        raise ErrorPerfil(
            f"Falta el archivo '.env' dentro de '{carpeta}/'. "
            "Crealo con la línea GEMINI_API_KEY=tu_clave."
        )

    try:
        with open(ruta_json, "r", encoding="utf-8") as f:
            datos = json.load(f)
    except json.JSONDecodeError as e:
        raise ErrorPerfil(f"El archivo '{ruta_json}' tiene un error de formato JSON (revisá comas y comillas): {e}")

    campos_requeridos = ["nombre", "puesto_buscado", "modalidad", "ubicacion", "spreadsheet_id"]
    for campo in campos_requeridos:
        valor = str(datos.get(campo, "")).strip()
        if not valor or "PEGAR_AQUI" in valor:
            raise ErrorPerfil(f"El campo '{campo}' está vacío o sin configurar en '{ruta_json}'.")

    spreadsheet_id = str(datos["spreadsheet_id"]).split("/edit")[0].strip()

    with open(ruta_maestro, "r", encoding="utf-8") as f:
        texto_maestro = f.read().strip()

    if len(texto_maestro) < 50:
        raise ErrorPerfil(
            f"El archivo '{ruta_maestro}' está vacío o es demasiado corto. "
            "Completalo con tu formación, experiencia y habilidades."
        )

    env_vars = dotenv_values(ruta_env)
    api_key = str(env_vars.get("GEMINI_API_KEY", "")).strip()
    if not api_key or "PEGAR_AQUI" in api_key:
        raise ErrorPerfil(
            f"Falta configurar 'GEMINI_API_KEY' en '{ruta_env}'. "
            "Obtené una clave gratuita en https://aistudio.google.com/"
        )

    return Perfil(
        carpeta=carpeta,
        nombre=str(datos["nombre"]).strip(),
        puesto_buscado=str(datos["puesto_buscado"]).strip(),
        modalidad=str(datos["modalidad"]).strip(),
        ubicacion=str(datos["ubicacion"]).strip(),
        score_minimo=int(datos.get("score_minimo", 60)),
        limite_borradores_diarios=int(datos.get("limite_borradores_diarios", 10)),
        dias_max_antiguedad=int(datos.get("dias_max_antiguedad", 7)),
        gmail_label=str(datos.get("gmail_label", "Ofertas")).strip(),
        spreadsheet_id=spreadsheet_id,
        sheet_name=str(datos.get("sheet_name", "Ofertas")).strip(),
        gemini_api_key=api_key,
        perfil_maestro=texto_maestro,
        cv_path=ruta_cv,
        token_path=ruta_token
    )

# Asegurate de tener arriba: from datetime import datetime

def obtener_uso_ia_hoy(carpeta: str = CARPETA_PERFIL) -> int:
    """Devuelve la cantidad de llamadas realizadas hoy a la API de Gemini."""
    ruta_uso = os.path.join(carpeta, "uso_ia.json")
    hoy = datetime.now().strftime("%Y-%m-%d")
    if not os.path.exists(ruta_uso):
        return 0
    try:
        with open(ruta_uso, "r", encoding="utf-8") as f:
            datos = json.load(f)
        if datos.get("fecha") == hoy:
            return int(datos.get("llamadas", 0))
    except Exception:
        pass
    return 0


def registrar_uso_ia_hoy(llamadas_nuevas: int, carpeta: str = CARPETA_PERFIL) -> int:
    """Suma llamadas al contador diario del perfil y devuelve el total acumulado de hoy."""
    if llamadas_nuevas <= 0 or not os.path.isdir(carpeta):
        return obtener_uso_ia_hoy(carpeta)

    hoy = datetime.now().strftime("%Y-%m-%d")
    total_hoy = obtener_uso_ia_hoy(carpeta) + llamadas_nuevas
    ruta_uso = os.path.join(carpeta, "uso_ia.json")

    with open(ruta_uso, "w", encoding="utf-8") as f:
        json.dump({"fecha": hoy, "llamadas": total_hoy}, f, indent=2)

    return total_hoy