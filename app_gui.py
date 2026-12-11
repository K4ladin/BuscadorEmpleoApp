import os
import re
import json
import math
import time
import queue
import shutil
import logging
import threading
import webbrowser
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import customtkinter as ctk
from dotenv import dotenv_values
from google.genai.errors import APIError
from googleapiclient.errors import HttpError

from config import CARPETA_PERFIL, CREDENTIALS_FILE, logger
from perfil import (
    cargar_perfil,
    obtener_uso_ia_hoy,
    ErrorPerfil
)
from gmail_lector import obtener_credenciales_google
from hojas import GestorSheets
from main import ejecutar_pipeline


# Límite orientativo diario de referencia para mostrar alerta visual en nivel gratuito
LIMITE_REFERENCIA_IA_DIARIO = 500

# ---------------------------------------------------------------------------
# PALETA
# ---------------------------------------------------------------------------
FONDO_APP = "#242424"
FONDO_PANEL = "#1e293b"
FONDO_OSCURO = "#0f172a"
AZUL = "#2563eb"
AZUL_HOVER = "#1d4ed8"
CIAN = "#38bdf8"
VERDE = "#4ade80"
VERDE_BTN = "#16a34a"
VERDE_BTN_HOVER = "#15803d"
ROJO = "#f87171"
AMBAR = "#fbbf24"
GRIS_BTN = "#334155"
GRIS_BTN_HOVER = "#475569"
TEXTO = "#DCE4EE"
TEXTO_SUAVE = "#94a3b8"
BORDE = "#565B5E"
BORDE_FOCO = "#2563eb"

COLORES_LOG = {"info": "#e2e8f0", "warning": AMBAR, "error": ROJO}

# Color del texto del estado en la tabla (se busca por prefijo, sin importar mayúsculas)
COLORES_ESTADO = {
    "nueva": CIAN,
    "evaluada": "#a78bfa",
    "descartada": "#64748b",
    "lista": AMBAR,
    "postulada": VERDE,
    "respuesta": "#34d399",
}


# ---------------------------------------------------------------------------
# UTILIDADES DE ANIMACIÓN (todas basadas en widget.after, sin hilos extra)
# ---------------------------------------------------------------------------
def _hex_a_rgb(color: str):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def mezclar_color(c1: str, c2: str, t: float) -> str:
    """Devuelve el color intermedio entre c1 y c2 (t entre 0 y 1). Si no son hex válidos, devuelve c2."""
    try:
        r1, g1, b1 = _hex_a_rgb(c1)
        r2, g2, b2 = _hex_a_rgb(c2)
    except Exception:
        return c2
    t = max(0.0, min(1.0, t))
    return "#{:02x}{:02x}{:02x}".format(
        round(r1 + (r2 - r1) * t),
        round(g1 + (g2 - g1) * t),
        round(b1 + (b2 - b1) * t),
    )


def ease_out(t: float) -> float:
    """Arranca rápido y frena al final (se siente natural)."""
    return 1 - (1 - t) ** 3


def animar(widget, duracion_ms: int, al_paso, al_terminar=None, intervalo: int = 16):
    """Ejecuta al_paso(t) con t de 0 a 1 durante duracion_ms. Se corta sola si el widget se destruye."""
    inicio = time.perf_counter()

    def tick():
        try:
            if not widget.winfo_exists():
                return
            t = min(1.0, (time.perf_counter() - inicio) * 1000 / max(1, duracion_ms))
            al_paso(t)
            if t < 1.0:
                widget.after(intervalo, tick)
            elif al_terminar:
                al_terminar()
        except tk.TclError:
            pass

    tick()


def animar_color(widget, opcion: str, desde: str, hasta: str, duracion_ms: int = 300):
    """Transición suave de una opción de color (fg_color, text_color, border_color, progress_color...)."""
    clave = f"_tok_{opcion}"
    setattr(widget, clave, getattr(widget, clave, 0) + 1)
    mi_token = getattr(widget, clave)

    def paso(t):
        if getattr(widget, clave) != mi_token:
            return  # otra animación del mismo color tomó el control
        widget.configure(**{opcion: mezclar_color(desde, hasta, ease_out(t))})

    animar(widget, duracion_ms, paso)


def animar_numero(label, desde: int, hasta: int, formatear, duracion_ms: int = 450):
    """Cuenta de un número a otro dentro de un label."""
    label._anim_num = getattr(label, "_anim_num", 0) + 1
    mi_id = label._anim_num

    def paso(t):
        if label._anim_num != mi_id:
            return
        label.configure(text=formatear(round(desde + (hasta - desde) * ease_out(t))))

    animar(label, duracion_ms, paso)


def fade_in_ventana(ventana, duracion_ms: int = 280):
    """Aparición gradual de la ventana. Si el sistema no soporta transparencia, no hace nada."""
    try:
        ventana.attributes("-alpha", 0.0)
    except tk.TclError:
        return

    def paso(t):
        try:
            ventana.attributes("-alpha", ease_out(t))
        except tk.TclError:
            pass

    animar(ventana, duracion_ms, paso)


def sacudir_ventana(ventana):
    """Pequeña sacudida horizontal para indicar un error de validación."""
    coincidencia = re.search(r"\+(-?\d+)\+(-?\d+)$", ventana.geometry())
    if not coincidencia:
        return
    x, y = int(coincidencia.group(1)), int(coincidencia.group(2))
    desplazamientos = [0, -10, 10, -8, 8, -5, 5, -2, 2, 0]

    def paso(i):
        try:
            if i >= len(desplazamientos) or not ventana.winfo_exists():
                return
            ventana.geometry(f"+{x + desplazamientos[i]}+{y}")
            ventana.after(28, lambda: paso(i + 1))
        except tk.TclError:
            pass

    paso(0)


def hover_suave(boton, base: str, hover: str, duracion_ms: int = 140):
    """Reemplaza el hover instantáneo de CTkButton por una transición de color."""
    boton.configure(fg_color=base, hover=False)

    def entrar(_e):
        if boton.cget("state") == "disabled":
            return
        animar_color(boton, "fg_color", boton.cget("fg_color"), hover, duracion_ms)

    def salir(_e):
        if boton.cget("state") == "disabled":
            return
        animar_color(boton, "fg_color", boton.cget("fg_color"), base, duracion_ms)

    boton.bind("<Enter>", entrar, add="+")
    boton.bind("<Leave>", salir, add="+")


def enfoque_suave(entry):
    """El borde del campo se ilumina en azul al escribir en él."""
    entry._invalido = False

    def entrar(_e):
        if not entry._invalido:
            animar_color(entry, "border_color", BORDE, BORDE_FOCO, 180)

    def salir(_e):
        if not entry._invalido:
            animar_color(entry, "border_color", BORDE_FOCO, BORDE, 180)

    entry.bind("<FocusIn>", entrar, add="+")
    entry.bind("<FocusOut>", salir, add="+")


class Toast(ctk.CTkFrame):
    """Notificación breve que entra deslizando desde abajo a la derecha y se retira sola."""
    ESTILOS = {
        "ok": ("#14532d", VERDE),
        "info": ("#0c4a6e", CIAN),
        "aviso": ("#78350f", AMBAR),
        "error": ("#7f1d1d", ROJO),
    }

    def __init__(self, parent, texto: str, tipo: str = "info", duracion_ms: int = 2800):
        fondo, acento = self.ESTILOS.get(tipo, self.ESTILOS["info"])
        super().__init__(parent, fg_color=fondo, corner_radius=10, border_width=1, border_color=acento)
        ctk.CTkLabel(
            self,
            text=texto,
            text_color="#f8fafc",
            font=ctk.CTkFont(size=12, weight="bold"),
            wraplength=380,
            justify="left"
        ).pack(padx=16, pady=10)

        self.place(relx=1.0, rely=1.0, x=-20, y=90, anchor="se")
        self.tkraise()

        animar(
            self, 280,
            lambda t: self.place_configure(y=int(90 - 110 * ease_out(t))),
            al_terminar=lambda: self.after(duracion_ms, self._salir)
        )

    def _salir(self):
        try:
            if not self.winfo_exists():
                return
            animar(
                self, 220,
                lambda t: self.place_configure(y=int(-20 + 110 * t)),
                al_terminar=self.destroy
            )
        except tk.TclError:
            pass


def tag_estado(estado) -> str:
    texto = str(estado).strip().lower()
    for clave in COLORES_ESTADO:
        if texto.startswith(clave):
            return f"e_{clave}"
    return "e_otro"


def traducir_error_amigable(err: Exception) -> str:
    """Convierte errores técnicos de Python o APIs en mensajes claros para usuarios no técnicos."""
    if isinstance(err, ErrorPerfil):
        return str(err)

    texto = str(err)

    if "invalid_grant" in texto or "Token has been expired" in texto:
        return (
            "Tu sesión de Google venció o fue revocada.\n\n"
            "Solución: Borrá el archivo 'token_gmail.json' dentro de la carpeta 'perfil/' "
            "y volvé a ejecutar para iniciar sesión nuevamente en el navegador."
        )

    if isinstance(err, APIError) or "generativelanguage" in texto:
        if "429" in texto or "RESOURCE_EXHAUSTED" in texto:
            return (
                "Se alcanzó el límite gratuito temporal de consultas a la IA de Gemini.\n\n"
                "Solución: Esperá unos minutos o continuá mañana sin costo."
            )
        if "400" in texto or "403" in texto or "API_KEY_INVALID" in texto:
            return (
                "La clave (API Key) de Gemini es inválida o no tiene permisos.\n\n"
                "Solución: Abrí 'Configurar mi perfil' y verificá que hayas pegado bien la clave de Google AI Studio."
            )
        if "503" in texto:
            return "Los servidores de Google Gemini están temporalmente saturados. Intentá de nuevo en unos minutos."

    if isinstance(err, HttpError):
        if err.resp.status == 404:
            return (
                "No se encontró la planilla de Google Sheets.\n\n"
                "Solución: Verificá en 'Configurar mi perfil' que el ID de Google Sheets sea correcto "
                "y que la pestaña inferior se llame exactamente 'Ofertas'."
            )
        if err.resp.status == 403:
            return (
                "No tenés permisos para acceder a esa planilla de Google Sheets o a Gmail.\n\n"
                "Solución: Asegurate de iniciar sesión con la misma cuenta de Google dueña de la planilla."
            )

    if "Unable to parse range" in texto:
        return (
            "Tu planilla de Google Sheets no tiene una pestaña llamada 'Ofertas'.\n\n"
            "Solución: Abrí tu Google Sheet, renombrá la pestaña inferior a 'Ofertas' y volvé a intentar."
        )

    if "NameResolutionError" in texto or "Failed to establish a new connection" in texto:
        return "Sin conexión a internet. Verificá tu red Wi-Fi o cable y volvé a intentarlo."

    return f"Ocurrió un inconveniente inesperado:\n{texto}"


class ColaLogsHandler(logging.Handler):
    """Captura los logs del motor en una cola segura para mostrarlos en la ventana sin congelarla."""
    def __init__(self, cola: queue.Queue):
        super().__init__()
        self.cola = cola
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.cola.put(self.format(record))


class VentanaConfigurarPerfil(ctk.CTkToplevel):
    """Asistente visual para crear o editar la carpeta perfil/ sin tocar archivos manualmente."""
    def __init__(self, parent, on_guardado_callback):
        super().__init__(parent)
        fade_in_ventana(self)
        self.title("Configurar mi perfil de búsqueda")
        self.geometry("640x720")
        self.resizable(False, True)
        self.transient(parent)
        self.grab_set()

        self.on_guardado = on_guardado_callback
        self.ruta_cv_seleccionado = None
        self.ruta_creds_seleccionado = None

        self._construir_formulario()
        self._cargar_valores_existentes()

    def _construir_formulario(self):
        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=20, pady=15)

        ctk.CTkLabel(
            scroll,
            text="Datos del Candidato y Credenciales",
            font=ctk.CTkFont(size=18, weight="bold")
        ).pack(anchor="w", pady=(0, 12))

        self.entry_nombre = self._crear_campo(scroll, "Nombre completo (para firmas y asuntos):")
        self.entry_puesto = self._crear_campo(scroll, "Puestos buscados (ej. Analista de Datos / Soporte IT):")
        self.entry_ubicacion = self._crear_campo(scroll, "Ubicación y zonas aceptadas:")
        self.entry_modalidad = self._crear_campo(scroll, "Modalidad (ej. Remoto, Híbrido o Presencial):")
        self.entry_sheet_id = self._crear_campo(scroll, "ID de tu Google Sheet (el código largo de la URL):")
        self.entry_api_key = self._crear_campo(scroll, "API Key gratuita de Google Gemini (AIza...):", oculto=True)

        # Fila compacta de parámetros numéricos y etiqueta
        fila_nums = ctk.CTkFrame(scroll, fg_color="transparent")
        fila_nums.pack(fill="x", pady=6)

        col1 = ctk.CTkFrame(fila_nums, fg_color="transparent")
        col1.pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkLabel(col1, text="Etiqueta Gmail:", font=ctk.CTkFont(size=12)).pack(anchor="w")
        self.entry_label = ctk.CTkEntry(col1)
        self.entry_label.pack(fill="x")

        col2 = ctk.CTkFrame(fila_nums, fg_color="transparent")
        col2.pack(side="left", expand=True, fill="x", padx=6)
        ctk.CTkLabel(col2, text="Score mínimo (0-100):", font=ctk.CTkFont(size=12)).pack(anchor="w")
        self.entry_score = ctk.CTkEntry(col2)
        self.entry_score.pack(fill="x")

        col3 = ctk.CTkFrame(fila_nums, fg_color="transparent")
        col3.pack(side="left", expand=True, fill="x", padx=(6, 0))
        ctk.CTkLabel(col3, text="Borradores máx/día:", font=ctk.CTkFont(size=12)).pack(anchor="w")
        self.entry_limite = ctk.CTkEntry(col3)
        self.entry_limite.pack(fill="x")

        for entry in (self.entry_label, self.entry_score, self.entry_limite):
            enfoque_suave(entry)

        # Perfil maestro
        ctk.CTkLabel(
            scroll,
            text="Perfil Maestro (experiencia real, estudios, habilidades y puestos a descartar):",
            font=ctk.CTkFont(size=12)
        ).pack(anchor="w", pady=(10, 4))
        self.txt_maestro = ctk.CTkTextbox(scroll, height=160)
        self.txt_maestro.pack(fill="x", pady=(0, 12))
        self.txt_maestro._invalido = False

        # Selectores de archivos (CV PDF y credentials.json)
        frame_archivos = ctk.CTkFrame(scroll, fg_color=FONDO_PANEL, corner_radius=8)
        frame_archivos.pack(fill="x", pady=8)

        fila_cv = ctk.CTkFrame(frame_archivos, fg_color="transparent")
        fila_cv.pack(fill="x", padx=12, pady=8)
        btn_cv = ctk.CTkButton(
            fila_cv,
            text="Seleccionar CV (PDF)",
            width=170,
            command=self._elegir_cv
        )
        btn_cv.pack(side="left")
        hover_suave(btn_cv, AZUL, AZUL_HOVER)
        self.lbl_cv_estado = ctk.CTkLabel(fila_cv, text="Sin archivo seleccionado", text_color=TEXTO_SUAVE)
        self.lbl_cv_estado.pack(side="left", padx=12)

        fila_creds = ctk.CTkFrame(frame_archivos, fg_color="transparent")
        fila_creds.pack(fill="x", padx=12, pady=(0, 8))
        btn_creds = ctk.CTkButton(
            fila_creds,
            text="Cargar credentials.json",
            width=170,
            command=self._elegir_creds
        )
        btn_creds.pack(side="left")
        hover_suave(btn_creds, GRIS_BTN, GRIS_BTN_HOVER)
        creds_ok = os.path.exists(CREDENTIALS_FILE)
        self.lbl_creds_estado = ctk.CTkLabel(
            fila_creds,
            text="Ya configurado en carpeta raíz" if creds_ok else "Falta cargar credentials.json",
            text_color=VERDE if creds_ok else AMBAR
        )
        self.lbl_creds_estado.pack(side="left", padx=12)

        # Botones inferiores
        fila_btns = ctk.CTkFrame(self, fg_color="transparent")
        fila_btns.pack(fill="x", padx=20, pady=12)
        ctk.CTkButton(
            fila_btns,
            text="Cancelar",
            fg_color="transparent",
            border_width=1,
            command=self.destroy
        ).pack(side="right", padx=(8, 0))
        btn_guardar = ctk.CTkButton(
            fila_btns,
            text="Guardar configuración",
            command=self._guardar
        )
        btn_guardar.pack(side="right")
        hover_suave(btn_guardar, VERDE_BTN, VERDE_BTN_HOVER)

        # Mensaje de error en línea (reemplaza a los cuadros emergentes de validación)
        self.lbl_error = ctk.CTkLabel(
            fila_btns,
            text="",
            text_color=ROJO,
            font=ctk.CTkFont(size=12),
            wraplength=330,
            justify="left",
            anchor="w"
        )
        self.lbl_error.pack(side="left", fill="x", expand=True)

    def _crear_campo(self, parent, etiqueta: str, oculto: bool = False) -> ctk.CTkEntry:
        ctk.CTkLabel(parent, text=etiqueta, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(6, 2))
        entry = ctk.CTkEntry(parent, show="*" if oculto else "")
        entry.pack(fill="x")
        enfoque_suave(entry)
        return entry

    def _marcar_invalido(self, widget):
        """Resalta en rojo un campo incompleto; vuelve a la normalidad apenas el usuario escribe."""
        widget._invalido = True
        if isinstance(widget, ctk.CTkTextbox):
            widget.configure(border_width=2, border_color=ROJO)
        else:
            animar_color(widget, "border_color", BORDE, ROJO, 250)

        def limpiar(_e=None):
            if not getattr(widget, "_invalido", False):
                return
            widget._invalido = False
            if isinstance(widget, ctk.CTkTextbox):
                widget.configure(border_width=0)
            else:
                animar_color(widget, "border_color", ROJO, BORDE_FOCO, 250)

        widget.bind("<Key>", limpiar, add="+")

    def _mostrar_error(self, texto: str, invalidos=()):
        self.lbl_error.configure(text=texto)
        animar_color(self.lbl_error, "text_color", FONDO_APP, ROJO, 350)
        for widget in invalidos:
            self._marcar_invalido(widget)
        sacudir_ventana(self)

    def _cargar_valores_existentes(self):
        ruta_json = os.path.join(CARPETA_PERFIL, "perfil.json")
        ruta_maestro = os.path.join(CARPETA_PERFIL, "perfil_maestro.txt")
        ruta_env = os.path.join(CARPETA_PERFIL, ".env")
        ruta_cv = os.path.join(CARPETA_PERFIL, "cv.pdf")

        datos = {}
        if os.path.exists(ruta_json):
            try:
                with open(ruta_json, "r", encoding="utf-8") as f:
                    datos = json.load(f)
            except Exception:
                pass

        self.entry_nombre.insert(0, datos.get("nombre", ""))
        self.entry_puesto.insert(0, datos.get("puesto_buscado", ""))
        self.entry_ubicacion.insert(0, datos.get("ubicacion", ""))
        self.entry_modalidad.insert(0, datos.get("modalidad", "Remoto, Híbrido o Presencial"))
        self.entry_sheet_id.insert(0, datos.get("spreadsheet_id", ""))
        self.entry_label.insert(0, datos.get("gmail_label", "Ofertas"))
        self.entry_score.insert(0, str(datos.get("score_minimo", 60)))
        self.entry_limite.insert(0, str(datos.get("limite_borradores_diarios", 10)))

        if os.path.exists(ruta_env):
            env_vars = dotenv_values(ruta_env)
            self.entry_api_key.insert(0, env_vars.get("GEMINI_API_KEY", ""))

        if os.path.exists(ruta_maestro):
            with open(ruta_maestro, "r", encoding="utf-8") as f:
                self.txt_maestro.insert("1.0", f.read())

        if os.path.exists(ruta_cv):
            self.lbl_cv_estado.configure(text="CV actual cargado (cv.pdf)")
            animar_color(self.lbl_cv_estado, "text_color", TEXTO_SUAVE, VERDE, 400)

    def _elegir_cv(self):
        ruta = filedialog.askopenfilename(
            title="Seleccionar tu CV en formato PDF",
            filetypes=[("Archivos PDF", "*.pdf")]
        )
        if ruta:
            self.ruta_cv_seleccionado = ruta
            self.lbl_cv_estado.configure(text=os.path.basename(ruta))
            animar_color(self.lbl_cv_estado, "text_color", TEXTO_SUAVE, VERDE, 400)

    def _elegir_creds(self):
        ruta = filedialog.askopenfilename(
            title="Seleccionar credentials.json de Google Cloud",
            filetypes=[("Archivos JSON", "*.json")]
        )
        if ruta:
            self.ruta_creds_seleccionado = ruta
            self.lbl_creds_estado.configure(text=os.path.basename(ruta))
            animar_color(self.lbl_creds_estado, "text_color", AMBAR, VERDE, 400)

    def _guardar(self):
        nombre = self.entry_nombre.get().strip()
        puesto = self.entry_puesto.get().strip()
        ubicacion = self.entry_ubicacion.get().strip()
        modalidad = self.entry_modalidad.get().strip()
        sheet_id = self.entry_sheet_id.get().strip().split("/edit")[0]
        api_key = self.entry_api_key.get().strip()
        maestro = self.txt_maestro.get("1.0", "end").strip()

        obligatorios = [
            (self.entry_nombre, nombre),
            (self.entry_puesto, puesto),
            (self.entry_ubicacion, ubicacion),
            (self.entry_sheet_id, sheet_id),
            (self.entry_api_key, api_key),
        ]
        invalidos = [widget for widget, valor in obligatorios if not valor]
        if len(maestro) < 30:
            invalidos.append(self.txt_maestro)

        if invalidos:
            self._mostrar_error(
                "Completá los campos marcados en rojo (el perfil maestro necesita al menos 30 caracteres).",
                invalidos
            )
            return

        try:
            score_min = int(self.entry_score.get().strip() or 60)
            limite_borr = int(self.entry_limite.get().strip() or 10)
        except ValueError:
            self._mostrar_error(
                "Score mínimo y borradores por día deben ser números.",
                [self.entry_score, self.entry_limite]
            )
            return

        os.makedirs(CARPETA_PERFIL, exist_ok=True)

        datos_json = {
            "nombre": nombre,
            "puesto_buscado": puesto,
            "modalidad": modalidad,
            "ubicacion": ubicacion,
            "score_minimo": score_min,
            "limite_borradores_diarios": limite_borr,
            "dias_max_antiguedad": 7,
            "gmail_label": self.entry_label.get().strip() or "Ofertas",
            "spreadsheet_id": sheet_id,
            "sheet_name": "Ofertas"
        }

        with open(os.path.join(CARPETA_PERFIL, "perfil.json"), "w", encoding="utf-8") as f:
            json.dump(datos_json, f, indent=2, ensure_ascii=False)

        with open(os.path.join(CARPETA_PERFIL, "perfil_maestro.txt"), "w", encoding="utf-8") as f:
            f.write(maestro)

        with open(os.path.join(CARPETA_PERFIL, ".env"), "w", encoding="utf-8") as f:
            f.write(f"GEMINI_API_KEY={api_key}\n")

        if self.ruta_cv_seleccionado:
            shutil.copy2(self.ruta_cv_seleccionado, os.path.join(CARPETA_PERFIL, "cv.pdf"))

        if self.ruta_creds_seleccionado:
            shutil.copy2(self.ruta_creds_seleccionado, CREDENTIALS_FILE)

        # El aviso de "perfil guardado" lo muestra la ventana principal como notificación animada
        self.on_guardado()
        self.destroy()


class BuscadorEmpleoApp(ctk.CTk):
    """Ventana principal de la aplicación."""
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        fade_in_ventana(self, 350)

        self.title("Buscador de Empleo Automatizado")
        self.geometry("1040x720")
        self.minsize(900, 620)

        self.en_ejecucion = False
        self.cola_logs = queue.Queue()
        self.links_por_item = {}

        # Estado de animaciones
        self._ia_mostrado = 0
        self._total_mostrado = 0
        self._prog_token = 0
        self._reveal_token = 0
        self._pulso_activo = False
        self._pulso_token = 0
        self._toast = None
        self._n_lineas_log = 0
        self._fila_hover = None
        self._tags_base = {}
        self._avisar_tabla = False

        # Conectar logger del motor a nuestra cola visual
        handler_gui = ColaLogsHandler(self.cola_logs)
        logger.addHandler(handler_gui)

        self._construir_interfaz()
        self._refrescar_estado_perfil()
        self.after(100, self._procesar_cola_logs)

        # Cargar ofertas existentes en segundo plano al abrir si el perfil está listo
        self.after(400, self._cargar_tabla_asincrono)

    # ------------------------------------------------------------------
    # CONSTRUCCIÓN
    # ------------------------------------------------------------------
    def _construir_interfaz(self):
        # --- BARRA SUPERIOR ---
        top_bar = ctk.CTkFrame(self, corner_radius=10, fg_color=FONDO_PANEL)
        top_bar.pack(fill="x", padx=16, pady=(14, 8))

        info_izq = ctk.CTkFrame(top_bar, fg_color="transparent")
        info_izq.pack(side="left", padx=16, pady=12)

        self.lbl_titulo_perfil = ctk.CTkLabel(
            info_izq,
            text="Cargando perfil...",
            font=ctk.CTkFont(size=17, weight="bold")
        )
        self.lbl_titulo_perfil.pack(anchor="w")

        self.lbl_subtitulo_perfil = ctk.CTkLabel(
            info_izq,
            text="",
            font=ctk.CTkFont(size=12),
            text_color=TEXTO_SUAVE
        )
        self.lbl_subtitulo_perfil.pack(anchor="w")

        # Controles derechos de la barra superior
        controles_der = ctk.CTkFrame(top_bar, fg_color="transparent")
        controles_der.pack(side="right", padx=16, pady=12)

        self.lbl_contador_ia = ctk.CTkLabel(
            controles_der,
            text="Uso IA hoy: 0 llamadas",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=FONDO_OSCURO,
            corner_radius=6,
            padx=10,
            pady=6
        )
        self.lbl_contador_ia.pack(side="left", padx=(0, 12))

        btn_config = ctk.CTkButton(
            controles_der,
            text="Configurar mi perfil",
            width=155,
            command=self._abrir_configuracion
        )
        btn_config.pack(side="left")
        hover_suave(btn_config, GRIS_BTN, GRIS_BTN_HOVER)

        # --- PANEL DE ACCIÓN Y PROGRESO ---
        panel_accion = ctk.CTkFrame(self, corner_radius=10, fg_color=FONDO_PANEL)
        panel_accion.pack(fill="x", padx=16, pady=6)

        fila_controles = ctk.CTkFrame(panel_accion, fg_color="transparent")
        fila_controles.pack(fill="x", padx=16, pady=(12, 8))

        self.btn_ejecutar = ctk.CTkButton(
            fila_controles,
            text="▶  Ejecutar búsqueda",
            width=190,
            height=38,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._iniciar_ejecucion
        )
        self.btn_ejecutar.pack(side="left")
        hover_suave(self.btn_ejecutar, AZUL, AZUL_HOVER)

        self.var_dry_run = ctk.BooleanVar(value=False)
        self.switch_dry_run = ctk.CTkSwitch(
            fila_controles,
            text="Modo simulación (dry run — no crea borradores ni modifica Sheets)",
            variable=self.var_dry_run,
            font=ctk.CTkFont(size=12)
        )
        self.switch_dry_run.pack(side="left", padx=20)

        self.btn_refrescar_tabla = ctk.CTkButton(
            fila_controles,
            text="↻ Actualizar tabla",
            width=135,
            command=lambda: self._cargar_tabla_asincrono(avisar=True)
        )
        self.btn_refrescar_tabla.pack(side="right")
        hover_suave(self.btn_refrescar_tabla, GRIS_BTN, GRIS_BTN_HOVER)

        # Barra de progreso y estado actual
        fila_prog = ctk.CTkFrame(panel_accion, fg_color="transparent")
        fila_prog.pack(fill="x", padx=16, pady=(0, 12))

        self.lbl_estado_progreso = ctk.CTkLabel(
            fila_prog,
            text="Listo para ejecutar.",
            font=ctk.CTkFont(size=12),
            text_color="#cbd5e1"
        )
        self.lbl_estado_progreso.pack(anchor="w", pady=(0, 4))

        self.barra_progreso = ctk.CTkProgressBar(fila_prog, height=10, progress_color=AZUL)
        self.barra_progreso.set(0)
        self.barra_progreso.pack(fill="x")

        # --- TABLA DE OFERTAS ---
        panel_tabla = ctk.CTkFrame(self, corner_radius=10, fg_color=FONDO_PANEL)
        panel_tabla.pack(fill="both", expand=True, padx=16, pady=6)

        encabezado_tabla = ctk.CTkFrame(panel_tabla, fg_color="transparent")
        encabezado_tabla.pack(fill="x", padx=14, pady=(10, 4))

        ctk.CTkLabel(
            encabezado_tabla,
            text="Ofertas recientes en Google Sheets (doble clic en una fila para abrir el aviso)",
            font=ctk.CTkFont(size=13, weight="bold")
        ).pack(side="left")

        self.lbl_total_filas = ctk.CTkLabel(
            encabezado_tabla,
            text="0 ofertas",
            font=ctk.CTkFont(size=12),
            text_color=TEXTO_SUAVE
        )
        self.lbl_total_filas.pack(side="right")

        # Estilo oscuro para ttk.Treeview
        estilo = ttk.Style()
        estilo.theme_use("clam")
        estilo.configure(
            "Dark.Treeview",
            background=FONDO_OSCURO,
            foreground="#f8fafc",
            fieldbackground=FONDO_OSCURO,
            rowheight=28,
            borderwidth=0,
            font=("Segoe UI", 10)
        )
        estilo.configure(
            "Dark.Treeview.Heading",
            background=GRIS_BTN,
            foreground="#f8fafc",
            relief="flat",
            font=("Segoe UI", 10, "bold")
        )
        estilo.map("Dark.Treeview", background=[("selected", AZUL)])

        cont_tree = ctk.CTkFrame(panel_tabla, fg_color="transparent")
        cont_tree.pack(fill="both", expand=True, padx=14, pady=(0, 12))

        columnas = ("id", "puesto", "empresa", "score", "estado")
        self.tabla = ttk.Treeview(cont_tree, columns=columnas, show="headings", style="Dark.Treeview")
        self.tabla.heading("id", text="ID")
        self.tabla.heading("puesto", text="Puesto")
        self.tabla.heading("empresa", text="Empresa")
        self.tabla.heading("score", text="Score")
        self.tabla.heading("estado", text="Estado")

        self.tabla.column("id", width=55, anchor="center")
        self.tabla.column("puesto", width=390, anchor="w")
        self.tabla.column("empresa", width=230, anchor="w")
        self.tabla.column("score", width=80, anchor="center")
        self.tabla.column("estado", width=155, anchor="center")

        # Tags: filas alternadas (fondo), color por estado (texto) y resaltado al pasar el mouse
        self.tabla.tag_configure("par", background=FONDO_OSCURO)
        self.tabla.tag_configure("impar", background="#131d33")
        self.tabla.tag_configure("hover", background="#1e3a5f")
        for clave, color in COLORES_ESTADO.items():
            self.tabla.tag_configure(f"e_{clave}", foreground=color)
        self.tabla.tag_configure("e_otro", foreground="#f8fafc")

        scroll_y = ttk.Scrollbar(cont_tree, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=scroll_y.set)

        self.tabla.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")
        self.tabla.bind("<Double-1>", self._abrir_link_seleccionado)
        self.tabla.bind("<Motion>", self._on_hover_tabla)
        self.tabla.bind("<Leave>", self._on_salir_tabla)

        # --- CONSOLA DE LOGS EN VIVO ---
        panel_log = ctk.CTkFrame(self, corner_radius=10, fg_color=FONDO_PANEL)
        panel_log.pack(fill="x", padx=16, pady=(6, 14))

        self.lbl_actividad = ctk.CTkLabel(
            panel_log,
            text="●  Actividad en vivo",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXTO_SUAVE
        )
        self.lbl_actividad.pack(anchor="w", padx=14, pady=(8, 2))

        self.txt_log = ctk.CTkTextbox(
            panel_log,
            height=135,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color=FONDO_OSCURO,
            text_color=COLORES_LOG["info"]
        )
        self.txt_log.pack(fill="x", padx=14, pady=(0, 10))
        self.txt_log.configure(state="disabled")

    # ------------------------------------------------------------------
    # NOTIFICACIONES
    # ------------------------------------------------------------------
    def mostrar_toast(self, texto: str, tipo: str = "info"):
        if self._toast is not None:
            try:
                self._toast.destroy()
            except tk.TclError:
                pass
        self._toast = Toast(self, texto, tipo)

    # ------------------------------------------------------------------
    # ESTADO DEL PERFIL
    # ------------------------------------------------------------------
    def _refrescar_estado_perfil(self):
        llamadas_hoy = obtener_uso_ia_hoy()
        color_badge = AMBAR if llamadas_hoy >= LIMITE_REFERENCIA_IA_DIARIO else CIAN
        self.lbl_contador_ia.configure(text_color=color_badge)
        if llamadas_hoy != self._ia_mostrado:
            animar_numero(
                self.lbl_contador_ia, self._ia_mostrado, llamadas_hoy,
                lambda n: f"Uso IA hoy: {n} llamadas"
            )
            animar_color(self.lbl_contador_ia, "fg_color", "#1d4ed8", FONDO_OSCURO, 700)
            self._ia_mostrado = llamadas_hoy
        else:
            self.lbl_contador_ia.configure(text=f"Uso IA hoy: {llamadas_hoy} llamadas")

        try:
            perfil = cargar_perfil()
            self.lbl_titulo_perfil.configure(text=f"Candidato: {perfil.nombre}")
            self.lbl_subtitulo_perfil.configure(
                text=f"Objetivo: {perfil.puesto_buscado}  |  Score mín: {perfil.score_minimo}"
            )
            animar_color(self.lbl_titulo_perfil, "text_color", FONDO_PANEL, TEXTO, 450)
            animar_color(self.lbl_subtitulo_perfil, "text_color", FONDO_PANEL, TEXTO_SUAVE, 450)
            self.btn_ejecutar.configure(state="normal")
        except ErrorPerfil as e:
            self.lbl_titulo_perfil.configure(text="Perfil sin configurar o incompleto")
            self.lbl_subtitulo_perfil.configure(text=str(e)[:95])
            self.btn_ejecutar.configure(state="disabled")

    def _abrir_configuracion(self):
        VentanaConfigurarPerfil(self, on_guardado_callback=self._on_perfil_guardado)

    def _on_perfil_guardado(self):
        self._refrescar_estado_perfil()
        self._cargar_tabla_asincrono()
        self.mostrar_toast("Perfil guardado correctamente", "ok")

    # ------------------------------------------------------------------
    # LOGS EN VIVO
    # ------------------------------------------------------------------
    def _procesar_cola_logs(self):
        lineas = []
        while True:
            try:
                lineas.append(self.cola_logs.get_nowait())
            except queue.Empty:
                break

        if lineas:
            # Si llegan muchas líneas juntas no se anima cada una, para no recargar la interfaz
            animar_lineas = len(lineas) <= 12
            self.txt_log.configure(state="normal")

            for linea in lineas:
                if "[ERROR]" in linea or "[CRITICAL]" in linea:
                    base = COLORES_LOG["error"]
                elif "[WARNING]" in linea:
                    base = COLORES_LOG["warning"]
                else:
                    base = COLORES_LOG["info"]

                tag = f"ln{self._n_lineas_log}"
                self._n_lineas_log += 1
                self.txt_log.tag_config(tag, foreground="#ffffff" if animar_lineas else base)
                self.txt_log.insert("end", linea + "\n", tag)
                if animar_lineas:
                    self._desvanecer_linea(tag, base)

            # Recorte para que el log no crezca sin límite
            total = int(self.txt_log.index("end-1c").split(".")[0])
            if total > 600:
                self.txt_log.delete("1.0", f"{total - 500}.0")

            self.txt_log.see("end")
            self.txt_log.configure(state="disabled")

        self.after(100, self._procesar_cola_logs)

    def _desvanecer_linea(self, tag: str, color_final: str):
        """La línea nueva aparece resaltada en blanco y se asienta a su color."""
        def paso(t):
            self.txt_log.tag_config(tag, foreground=mezclar_color("#ffffff", color_final, ease_out(t)))
        animar(self, 700, paso, intervalo=40)

    # ------------------------------------------------------------------
    # PROGRESO Y PULSO DE EJECUCIÓN
    # ------------------------------------------------------------------
    def _actualizar_progreso_seguro(self, porcentaje: int, texto: str):
        self.after(0, lambda: self._aplicar_progreso(porcentaje, texto))

    def _aplicar_progreso(self, porcentaje: int, texto: str):
        self._animar_barra_a(porcentaje / 100.0)
        self.lbl_estado_progreso.configure(text=f"{texto} ({porcentaje}%)")
        animar_color(self.lbl_estado_progreso, "text_color", "#ffffff", "#cbd5e1", 450)

    def _animar_barra_a(self, objetivo: float, duracion_ms: int = 350):
        """La barra se desliza suavemente hasta el nuevo valor en lugar de saltar."""
        self._prog_token += 1
        mi_token = self._prog_token
        desde = self.barra_progreso.get()

        def paso(t):
            if mi_token != self._prog_token:
                return
            self.barra_progreso.set(desde + (objetivo - desde) * ease_out(t))

        animar(self, duracion_ms, paso)

    def _iniciar_pulso(self):
        """Mientras corre la búsqueda: botón y barra respiran, puntos animados y luz de actividad."""
        self._pulso_activo = True
        self._pulso_token += 1
        mi_token = self._pulso_token
        inicio = time.perf_counter()
        self.btn_ejecutar._tok_fg_color = getattr(self.btn_ejecutar, "_tok_fg_color", 0) + 1
        estado = {"puntos": -1}

        def tick():
            if not self._pulso_activo or mi_token != self._pulso_token:
                return
            transcurrido = time.perf_counter() - inicio
            onda = (math.sin(transcurrido * 3.2) + 1) / 2

            self.btn_ejecutar.configure(fg_color=mezclar_color(AZUL, "#3b82f6", onda))
            self.barra_progreso.configure(progress_color=mezclar_color(AZUL, CIAN, onda))
            self.lbl_actividad.configure(text_color=mezclar_color("#475569", VERDE, onda))

            puntos = int(transcurrido * 2.5) % 4
            if puntos != estado["puntos"]:
                estado["puntos"] = puntos
                self.btn_ejecutar.configure(text="Ejecutando" + ("." * puntos).ljust(3, "\u00a0"))

            self.after(50, tick)

        tick()

    def _detener_pulso(self):
        self._pulso_activo = False
        self._pulso_token += 1
        self.lbl_actividad.configure(text_color=TEXTO_SUAVE)
        self.btn_ejecutar.configure(fg_color=AZUL)

    # ------------------------------------------------------------------
    # EJECUCIÓN
    # ------------------------------------------------------------------
    def _iniciar_ejecucion(self):
        if self.en_ejecucion:
            return

        try:
            perfil = cargar_perfil()
        except ErrorPerfil as e:
            messagebox.showerror("Configuración incompleta", traducir_error_amigable(e))
            return

        self.en_ejecucion = True
        self.btn_ejecutar.configure(state="disabled", text="Ejecutando")
        self.switch_dry_run.configure(state="disabled")
        self.barra_progreso.configure(progress_color=AZUL)
        self._animar_barra_a(0.02, 250)
        self._iniciar_pulso()

        modo_simulacion = self.var_dry_run.get()
        hilo = threading.Thread(
            target=self._worker_ejecucion,
            args=(perfil, modo_simulacion),
            daemon=True
        )
        hilo.start()

    def _worker_ejecucion(self, perfil, dry_run: bool):
        try:
            resumen = ejecutar_pipeline(
                perfil=perfil,
                dry_run=dry_run,
                on_progreso=self._actualizar_progreso_seguro
            )
            self._cargar_tabla_directo(perfil)
            self.after(0, lambda: self._finalizar_ejecucion_ok(resumen, dry_run))
        except Exception as e:
            mensaje = traducir_error_amigable(e)
            logger.error(f"Error detenido en interfaz: {e}")
            self.after(0, lambda: self._finalizar_ejecucion_error(mensaje))

    def _finalizar_ejecucion_ok(self, resumen: dict, dry_run: bool):
        self.en_ejecucion = False
        self._detener_pulso()
        self.btn_ejecutar.configure(state="normal", text="▶  Ejecutar búsqueda")
        self.switch_dry_run.configure(state="normal")

        # La barra se completa y se tiñe de verde antes de mostrar el resumen
        self._animar_barra_a(1.0, 400)
        animar_color(self.barra_progreso, "progress_color", AZUL, VERDE, 500)
        self.lbl_estado_progreso.configure(text="Completado ✓")
        animar_color(self.lbl_estado_progreso, "text_color", VERDE, "#cbd5e1", 2000)
        self._refrescar_estado_perfil()

        titulo = "Simulación completada" if dry_run else "Búsqueda completada"
        detalle = (
            f"• Ofertas nuevas detectadas: {resumen['ofertas_nuevas']}\n"
            f"• Aprobadas por IA: {resumen['aprobadas']} (Descartadas: {resumen['descartadas']})\n"
            f"• Cartas redactadas: {resumen['cartas']}\n"
            f"• Borradores con CV creados: {resumen['borradores']}\n"
            f"• Ofertas de portales avisadas: {resumen['avisos_portal']}\n"
            f"• Seguimientos (7 días): {resumen['seguimientos']}\n"
            f"• Consultas IA usadas en esta corrida: {resumen['llamadas_ia']}"
        )
        self.after(600, lambda: messagebox.showinfo(titulo, detalle))

    def _finalizar_ejecucion_error(self, mensaje_amigable: str):
        self.en_ejecucion = False
        self._detener_pulso()
        self.btn_ejecutar.configure(state="normal", text="▶  Ejecutar búsqueda")
        self.switch_dry_run.configure(state="normal")
        animar_color(self.barra_progreso, "progress_color", AZUL, ROJO, 400)
        self.lbl_estado_progreso.configure(text="Ejecución detenida por un error.")
        animar_color(self.lbl_estado_progreso, "text_color", ROJO, "#cbd5e1", 2500)
        self.after(350, lambda: messagebox.showerror("Atención", mensaje_amigable))

    # ------------------------------------------------------------------
    # TABLA
    # ------------------------------------------------------------------
    def _cargar_tabla_asincrono(self, avisar: bool = False):
        try:
            perfil = cargar_perfil()
        except ErrorPerfil:
            return
        self._avisar_tabla = avisar
        self.btn_refrescar_tabla.configure(state="disabled", text="↻ Actualizando...")
        threading.Thread(target=self._cargar_tabla_directo, args=(perfil,), daemon=True).start()

    def _cargar_tabla_directo(self, perfil):
        try:
            creds = obtener_credenciales_google(perfil)
            sheets = GestorSheets(creds, perfil)
            ofertas = sheets.obtener_ofertas_recientes(limite=100)
            self.after(0, lambda: self._poblar_tabla(ofertas))
        except Exception as e:
            logger.warning(f"No se pudo actualizar la tabla visual: {e}")
            self.after(0, self._falla_carga_tabla)

    def _restaurar_boton_tabla(self):
        self.btn_refrescar_tabla.configure(
            state="normal", text="↻ Actualizar tabla", fg_color=GRIS_BTN
        )

    def _falla_carga_tabla(self):
        self._restaurar_boton_tabla()
        if self._avisar_tabla:
            self._avisar_tabla = False
            self.mostrar_toast("No se pudo actualizar la tabla (ver actividad en vivo)", "error")

    def _poblar_tabla(self, ofertas: list[dict]):
        self._reveal_token += 1
        token = self._reveal_token

        for item in self.tabla.get_children():
            self.tabla.delete(item)
        self.links_por_item.clear()
        self._tags_base.clear()
        self._fila_hover = None

        # El contador de filas "cuenta" hasta el total
        animar_numero(
            self.lbl_total_filas, self._total_mostrado, len(ofertas),
            lambda n: f"{n} ofertas cargadas"
        )
        self._total_mostrado = len(ofertas)

        # Las filas aparecen en tandas pequeñas para dar efecto de cascada
        self._insertar_lote(ofertas, 0, token)

    def _insertar_lote(self, ofertas: list[dict], inicio: int, token: int, tamano: int = 4):
        if token != self._reveal_token:
            return  # llegó una carga más nueva, esta se descarta

        fin = min(inicio + tamano, len(ofertas))
        for idx in range(inicio, fin):
            of = ofertas[idx]
            score_txt = f"{of['score']}%" if str(of["score"]).strip() else "-"
            tags = (tag_estado(of["estado"]), "par" if idx % 2 == 0 else "impar")
            item_id = self.tabla.insert(
                "",
                "end",
                values=(of["id"], of["puesto"], of["empresa"], score_txt, of["estado"]),
                tags=tags
            )
            self._tags_base[item_id] = tags
            if of.get("link"):
                self.links_por_item[item_id] = of["link"]

        if fin < len(ofertas):
            self.after(14, lambda: self._insertar_lote(ofertas, fin, token, tamano))
        else:
            self._terminar_carga_tabla(len(ofertas))

    def _terminar_carga_tabla(self, total: int):
        self._restaurar_boton_tabla()
        if self._avisar_tabla:
            self._avisar_tabla = False
            self.mostrar_toast(f"Tabla actualizada · {total} ofertas", "ok")

    def _on_hover_tabla(self, evento):
        fila = self.tabla.identify_row(evento.y)
        if fila == self._fila_hover:
            return
        self._quitar_hover()
        if fila and fila in self._tags_base:
            self.tabla.item(fila, tags=(self._tags_base[fila][0], "hover"))
            self._fila_hover = fila
            # El fondo resaltado entra con una transición corta
            animar(
                self, 130,
                lambda t: self.tabla.tag_configure(
                    "hover", background=mezclar_color("#131d33", "#1e3a5f", ease_out(t))
                )
            )
        self.tabla.configure(cursor="hand2" if fila else "")

    def _quitar_hover(self):
        if self._fila_hover and self.tabla.exists(self._fila_hover):
            self.tabla.item(self._fila_hover, tags=self._tags_base.get(self._fila_hover, ()))
        self._fila_hover = None

    def _on_salir_tabla(self, _evento):
        self._quitar_hover()
        self.tabla.configure(cursor="")

    def _abrir_link_seleccionado(self, _event):
        seleccion = self.tabla.selection()
        if not seleccion:
            return
        link = self.links_por_item.get(seleccion[0])
        if link:
            webbrowser.open(link)


if __name__ == "__main__":
    app = BuscadorEmpleoApp()
    app.mainloop()