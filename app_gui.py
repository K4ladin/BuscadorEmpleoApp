import os
import json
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

OPCIONES_FILTRO_ESTADO = [
    "Todos",
    "Lista para postular",
    "Evaluada",
    "Postulada",
    "Nueva",
    "Descartada",
]

ETIQUETAS_COLUMNAS = {
    "id": "ID",
    "puesto": "Puesto",
    "empresa": "Empresa",
    "score": "Score",
    "estado": "Estado",
}


def traducir_error_amigable(err: Exception) -> str:
    """Convierte errores técnicos de Python o APIs en mensajes claros para usuarios no técnicos."""
    if isinstance(err, ErrorPerfil):
        return str(err)

    texto = str(err)

    if "invalid_grant" in texto or "Token has been expired" in texto:
        return (
            "Tu sesión de Google venció o fue revocada.\n\n"
            "Solución: Volvé a ejecutar para renovar el inicio de sesión en el navegador "
            "(o borrá 'token_gmail.json' dentro de 'perfil/' si el problema persiste)."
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


def parsear_score(valor: str) -> int | None:
    """Extrae un puntaje entero (0-100) desde formatos como '85', '85%' o '85/100'."""
    texto = str(valor or "").strip().replace("%", "")
    if not texto:
        return None
    if "/" in texto:
        texto = texto.split("/", 1)[0].strip()
    texto = texto.replace(",", ".")
    try:
        return int(round(float(texto)))
    except ValueError:
        return None


def estilo_por_score(score_num: int | None) -> tuple[str, str, str]:
    """Devuelve (tag_treeview, bg_badge, fg_badge) según el rango del puntaje."""
    if score_num is None:
        return ("score_vacio", "#334155", "#cbd5e1")
    if score_num >= 80:
        return ("score_alto", "#14532d", "#bbf7d0")
    if score_num >= 60:
        return ("score_medio", "#1e3a5f", "#bfdbfe")
    return ("score_bajo", "#5c2020", "#fecaca")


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

        ctk.CTkLabel(
            scroll,
            text="Perfil Maestro (experiencia real, estudios, habilidades y puestos a descartar):",
            font=ctk.CTkFont(size=12)
        ).pack(anchor="w", pady=(10, 4))
        self.txt_maestro = ctk.CTkTextbox(scroll, height=160)
        self.txt_maestro.pack(fill="x", pady=(0, 12))

        frame_archivos = ctk.CTkFrame(scroll, fg_color="#1e293b", corner_radius=8)
        frame_archivos.pack(fill="x", pady=8)

        fila_cv = ctk.CTkFrame(frame_archivos, fg_color="transparent")
        fila_cv.pack(fill="x", padx=12, pady=8)
        ctk.CTkButton(
            fila_cv,
            text="Seleccionar CV (PDF)",
            width=170,
            command=self._elegir_cv
        ).pack(side="left")
        self.lbl_cv_estado = ctk.CTkLabel(fila_cv, text="Sin archivo seleccionado", text_color="#94a3b8")
        self.lbl_cv_estado.pack(side="left", padx=12)

        fila_creds = ctk.CTkFrame(frame_archivos, fg_color="transparent")
        fila_creds.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkButton(
            fila_creds,
            text="Cargar credentials.json",
            width=170,
            fg_color="#334155",
            hover_color="#475569",
            command=self._elegir_creds
        ).pack(side="left")
        creds_ok = os.path.exists(CREDENTIALS_FILE)
        self.lbl_creds_estado = ctk.CTkLabel(
            fila_creds,
            text="Ya configurado en carpeta raíz" if creds_ok else "Falta cargar credentials.json",
            text_color="#4ade80" if creds_ok else "#fbbf24"
        )
        self.lbl_creds_estado.pack(side="left", padx=12)

        fila_btns = ctk.CTkFrame(self, fg_color="transparent")
        fila_btns.pack(fill="x", padx=20, pady=12)
        ctk.CTkButton(
            fila_btns,
            text="Cancelar",
            fg_color="transparent",
            border_width=1,
            command=self.destroy
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            fila_btns,
            text="Guardar configuración",
            fg_color="#16a34a",
            hover_color="#15803d",
            command=self._guardar
        ).pack(side="right")

    def _crear_campo(self, parent, etiqueta: str, oculto: bool = False) -> ctk.CTkEntry:
        ctk.CTkLabel(parent, text=etiqueta, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(6, 2))
        entry = ctk.CTkEntry(parent, show="*" if oculto else "")
        entry.pack(fill="x")
        return entry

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
            self.lbl_cv_estado.configure(text="CV actual cargado (cv.pdf)", text_color="#4ade80")

    def _elegir_cv(self):
        ruta = filedialog.askopenfilename(
            title="Seleccionar tu CV en formato PDF",
            filetypes=[("Archivos PDF", "*.pdf")]
        )
        if ruta:
            self.ruta_cv_seleccionado = ruta
            self.lbl_cv_estado.configure(text=os.path.basename(ruta), text_color="#4ade80")

    def _elegir_creds(self):
        ruta = filedialog.askopenfilename(
            title="Seleccionar credentials.json de Google Cloud",
            filetypes=[("Archivos JSON", "*.json")]
        )
        if ruta:
            self.ruta_creds_seleccionado = ruta
            self.lbl_creds_estado.configure(text=os.path.basename(ruta), text_color="#4ade80")

    def _guardar(self):
        nombre = self.entry_nombre.get().strip()
        puesto = self.entry_puesto.get().strip()
        ubicacion = self.entry_ubicacion.get().strip()
        modalidad = self.entry_modalidad.get().strip()
        sheet_id = self.entry_sheet_id.get().strip().split("/edit")[0]
        api_key = self.entry_api_key.get().strip()
        maestro = self.txt_maestro.get("1.0", "end-1c").strip()

        if not all([nombre, puesto, ubicacion, sheet_id, api_key]) or len(maestro) < 30:
            messagebox.showwarning(
                "Campos incompletos",
                "Completá todos los campos obligatorios y describí tu perfil maestro antes de guardar.",
                parent=self
            )
            return

        try:
            score_min = int(self.entry_score.get().strip() or 60)
            limite_borr = int(self.entry_limite.get().strip() or 10)
        except ValueError:
            messagebox.showwarning("Dato inválido", "Score mínimo y borradores por día deben ser números.", parent=self)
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

        messagebox.showinfo("Perfil guardado", "Tu configuración se guardó correctamente.", parent=self)
        self.on_guardado()
        self.destroy()


class BuscadorEmpleoApp(ctk.CTk):
    """Ventana principal de la aplicación."""
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("Buscador de Empleo Automatizado")
        self.geometry("1280x780")
        self.minsize(1060, 680)

        self.en_ejecucion = False
        self.guardando_sheets = False
        self.cola_logs = queue.Queue()

        # Estado de datos y tabla
        self.todas_ofertas: list[dict] = []
        self.ofertas_por_row: dict[int, dict] = {}
        self.oferta_seleccionada_row: int | None = None
        self.carta_modificada = False
        self._actualizando_tabla = False
        self._cargando_detalle = False
        self._job_feedback_copia = None

        # Estado de ordenamiento de columnas
        self.columna_orden: str | None = None
        self.orden_desc = True

        # Conectar logger del motor a nuestra cola visual
        handler_gui = ColaLogsHandler(self.cola_logs)
        logger.addHandler(handler_gui)

        self._construir_interfaz()
        self._limpiar_panel_detalle()
        self._refrescar_estado_perfil()
        self.after(100, self._procesar_cola_logs)

        # Cargar ofertas existentes en segundo plano al abrir si el perfil está listo
        self.after(400, self._cargar_tabla_asincrono)

    def _construir_interfaz(self):
        # --- BARRA SUPERIOR ---
        top_bar = ctk.CTkFrame(self, corner_radius=10, fg_color="#1e293b")
        top_bar.pack(fill="x", padx=16, pady=(12, 6))

        info_izq = ctk.CTkFrame(top_bar, fg_color="transparent")
        info_izq.pack(side="left", padx=16, pady=10)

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
            text_color="#94a3b8"
        )
        self.lbl_subtitulo_perfil.pack(anchor="w")

        controles_der = ctk.CTkFrame(top_bar, fg_color="transparent")
        controles_der.pack(side="right", padx=16, pady=10)

        self.lbl_contador_ia = ctk.CTkLabel(
            controles_der,
            text="Uso IA hoy: 0 llamadas",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#0f172a",
            corner_radius=6,
            padx=10,
            pady=6
        )
        self.lbl_contador_ia.pack(side="left", padx=(0, 12))

        ctk.CTkButton(
            controles_der,
            text="Configurar mi perfil",
            width=155,
            fg_color="#334155",
            hover_color="#475569",
            command=self._abrir_configuracion
        ).pack(side="left")

        # --- PANEL DE ACCIÓN Y PROGRESO ---
        panel_accion = ctk.CTkFrame(self, corner_radius=10, fg_color="#1e293b")
        panel_accion.pack(fill="x", padx=16, pady=5)

        fila_controles = ctk.CTkFrame(panel_accion, fg_color="transparent")
        fila_controles.pack(fill="x", padx=16, pady=(10, 6))

        self.btn_ejecutar = ctk.CTkButton(
            fila_controles,
            text="▶  Ejecutar búsqueda",
            width=190,
            height=36,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=self._iniciar_ejecucion
        )
        self.btn_ejecutar.pack(side="left")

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
            fg_color="#334155",
            hover_color="#475569",
            command=self._cargar_tabla_asincrono
        )
        self.btn_refrescar_tabla.pack(side="right")

        fila_prog = ctk.CTkFrame(panel_accion, fg_color="transparent")
        fila_prog.pack(fill="x", padx=16, pady=(0, 10))

        self.lbl_estado_progreso = ctk.CTkLabel(
            fila_prog,
            text="Listo para ejecutar.",
            font=ctk.CTkFont(size=12),
            text_color="#cbd5e1"
        )
        self.lbl_estado_progreso.pack(anchor="w", pady=(0, 4))

        self.barra_progreso = ctk.CTkProgressBar(fila_prog, height=9)
        self.barra_progreso.set(0)
        self.barra_progreso.pack(fill="x")

        # --- PANEL CENTRAL DIVIDIDO (TABLA + PANEL LATERAL) ---
        panel_central = ctk.CTkFrame(self, fg_color="transparent")
        panel_central.pack(fill="both", expand=True, padx=16, pady=5)
        panel_central.grid_columnconfigure(0, weight=1)
        panel_central.grid_columnconfigure(1, weight=0, minsize=415)
        panel_central.grid_rowconfigure(0, weight=1)

        # Izquierda: Filtros + Buscador + Tabla
        panel_tabla = ctk.CTkFrame(panel_central, corner_radius=10, fg_color="#1e293b")
        panel_tabla.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        # Barra de filtros y búsqueda
        barra_filtros = ctk.CTkFrame(panel_tabla, fg_color="transparent")
        barra_filtros.pack(fill="x", padx=12, pady=(10, 4))

        ctk.CTkLabel(
            barra_filtros,
            text="Estado:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#cbd5e1"
        ).pack(side="left", padx=(0, 6))

        self.var_filtro_estado = tk.StringVar(value="Todos")
        self.combo_estado = ctk.CTkOptionMenu(
            barra_filtros,
            values=OPCIONES_FILTRO_ESTADO,
            variable=self.var_filtro_estado,
            width=165,
            fg_color="#0f172a",
            button_color="#334155",
            button_hover_color="#475569",
            command=lambda _val: self._aplicar_filtros()
        )
        self.combo_estado.pack(side="left", padx=(0, 10))

        self.entry_buscar = ctk.CTkEntry(
            barra_filtros,
            placeholder_text="Buscar por puesto, empresa, fuente, email o ID...",
            fg_color="#0f172a",
            border_color="#334155"
        )
        self.entry_buscar.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.entry_buscar.bind("<KeyRelease>", lambda _e: self._aplicar_filtros())

        ctk.CTkButton(
            barra_filtros,
            text="Limpiar",
            width=70,
            fg_color="#334155",
            hover_color="#475569",
            command=self._limpiar_filtros
        ).pack(side="right")

        # Sub-barra: leyenda de colores por score y contador de filas
        barra_info_tabla = ctk.CTkFrame(panel_tabla, fg_color="transparent")
        barra_info_tabla.pack(fill="x", padx=12, pady=(2, 4))

        leyenda = ctk.CTkFrame(barra_info_tabla, fg_color="transparent")
        leyenda.pack(side="left")

        for texto_leg, color_leg in (
            ("● 80+ Alta", "#4ade80"),
            ("● 60–79 Media", "#60a5fa"),
            ("● Menor a 60", "#f87171"),
            ("● Sin score", "#94a3b8"),
        ):
            ctk.CTkLabel(
                leyenda,
                text=texto_leg,
                font=ctk.CTkFont(size=11),
                text_color=color_leg
            ).pack(side="left", padx=(0, 10))

        self.lbl_total_filas = ctk.CTkLabel(
            barra_info_tabla,
            text="0 ofertas",
            font=ctk.CTkFont(size=11),
            text_color="#94a3b8"
        )
        self.lbl_total_filas.pack(side="right")

        # Estilo oscuro para ttk.Treeview
        estilo = ttk.Style()
        estilo.theme_use("clam")
        estilo.configure(
            "Dark.Treeview",
            background="#0f172a",
            foreground="#f8fafc",
            fieldbackground="#0f172a",
            rowheight=28,
            borderwidth=0,
            font=("Segoe UI", 10)
        )
        estilo.configure(
            "Dark.Treeview.Heading",
            background="#334155",
            foreground="#f8fafc",
            relief="flat",
            font=("Segoe UI", 10, "bold")
        )
        estilo.map(
            "Dark.Treeview",
            background=[("selected", "#2563eb")],
            foreground=[("selected", "#ffffff")]
        )

        cont_tree = ctk.CTkFrame(panel_tabla, fg_color="transparent")
        cont_tree.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        columnas = ("id", "puesto", "empresa", "score", "estado")
        self.tabla = ttk.Treeview(
            cont_tree,
            columns=columnas,
            show="headings",
            selectmode="browse",
            style="Dark.Treeview"
        )

        for col in columnas:
            self.tabla.heading(
                col,
                text=ETIQUETAS_COLUMNAS[col],
                command=lambda c=col: self._ordenar_por_columna(c)
            )

        self.tabla.column("id", width=50, minwidth=42, stretch=False, anchor="center")
        self.tabla.column("puesto", width=290, minwidth=180, stretch=True, anchor="w")
        self.tabla.column("empresa", width=180, minwidth=120, stretch=True, anchor="w")
        self.tabla.column("score", width=68, minwidth=55, stretch=False, anchor="center")
        self.tabla.column("estado", width=135, minwidth=110, stretch=False, anchor="center")

        # Colores por rango de puntaje
        self.tabla.tag_configure("score_alto", background="#123524", foreground="#bbf7d0")
        self.tabla.tag_configure("score_medio", background="#172c4d", foreground="#bfdbfe")
        self.tabla.tag_configure("score_bajo", background="#3f2222", foreground="#fecaca")
        self.tabla.tag_configure("score_vacio", background="#0f172a", foreground="#cbd5e1")

        scroll_y = ttk.Scrollbar(cont_tree, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=scroll_y.set)

        self.tabla.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")

        self.tabla.bind("<<TreeviewSelect>>", self._on_seleccionar_fila)
        self.tabla.bind("<Double-1>", self._abrir_link_seleccionado)

        # Derecha: Panel lateral con detalle y carta editable
        panel_detalle = ctk.CTkFrame(panel_central, corner_radius=10, fg_color="#1e293b", width=415)
        panel_detalle.grid(row=0, column=1, sticky="nsew")
        panel_detalle.grid_propagate(False)
        panel_detalle.grid_columnconfigure(0, weight=1)
        panel_detalle.grid_rowconfigure(3, weight=1)  # El área de la carta absorbe el alto libre

        # Fila 0: Encabezado y metadatos
        header_det = ctk.CTkFrame(panel_detalle, fg_color="transparent")
        header_det.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))

        self.lbl_det_puesto = ctk.CTkLabel(
            header_det,
            text="Seleccioná una oferta de la tabla",
            font=ctk.CTkFont(size=14, weight="bold"),
            justify="left",
            anchor="w",
            wraplength=382
        )
        self.lbl_det_puesto.pack(anchor="w", fill="x")

        self.lbl_det_empresa = ctk.CTkLabel(
            header_det,
            text="Hacé clic en una fila para ver y editar su carta.",
            font=ctk.CTkFont(size=12),
            text_color="#94a3b8",
            justify="left",
            anchor="w",
            wraplength=382
        )
        self.lbl_det_empresa.pack(anchor="w", fill="x", pady=(2, 6))

        fila_badges = ctk.CTkFrame(header_det, fg_color="transparent")
        fila_badges.pack(fill="x", pady=(0, 4))

        self.lbl_det_score = ctk.CTkLabel(
            fila_badges,
            text="Score: -",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#334155",
            text_color="#cbd5e1",
            corner_radius=6,
            padx=8,
            pady=3
        )
        self.lbl_det_score.pack(side="left", padx=(0, 6))

        self.lbl_det_estado = ctk.CTkLabel(
            fila_badges,
            text="Estado: -",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#0f172a",
            text_color="#e2e8f0",
            corner_radius=6,
            padx=8,
            pady=3
        )
        self.lbl_det_estado.pack(side="left", padx=(0, 6))

        self.lbl_det_fecha_post = ctk.CTkLabel(
            fila_badges,
            text="",
            font=ctk.CTkFont(size=11),
            text_color="#94a3b8"
        )
        self.lbl_det_fecha_post.pack(side="left")

        self.lbl_det_meta = ctk.CTkLabel(
            header_det,
            text="",
            font=ctk.CTkFont(size=11),
            text_color="#94a3b8",
            justify="left",
            anchor="w",
            wraplength=382
        )
        self.lbl_det_meta.pack(anchor="w", fill="x")

        # Fila 1: Nota de evaluación / seguimiento
        self.lbl_det_seguimiento = ctk.CTkLabel(
            panel_detalle,
            text="",
            font=ctk.CTkFont(size=11),
            text_color="#cbd5e1",
            fg_color="#0f172a",
            corner_radius=6,
            justify="left",
            anchor="w",
            wraplength=365,
            padx=8,
            pady=5
        )
        self.lbl_det_seguimiento.grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 6))

        # Fila 2: Título de carta + contador de palabras / cambios
        barra_carta = ctk.CTkFrame(panel_detalle, fg_color="transparent")
        barra_carta.grid(row=2, column=0, sticky="ew", padx=14, pady=(2, 3))

        ctk.CTkLabel(
            barra_carta,
            text="Carta de presentación (editable)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#e2e8f0"
        ).pack(side="left")

        self.lbl_det_carta_info = ctk.CTkLabel(
            barra_carta,
            text="0 palabras",
            font=ctk.CTkFont(size=11),
            text_color="#94a3b8"
        )
        self.lbl_det_carta_info.pack(side="right")

        # Fila 3: Editor de carta
        self.txt_carta = ctk.CTkTextbox(
            panel_detalle,
            wrap="word",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color="#0f172a",
            text_color="#f8fafc",
            border_width=1,
            border_color="#334155"
        )
        self.txt_carta.grid(row=3, column=0, sticky="nsew", padx=14, pady=(0, 8))
        self.txt_carta.bind("<KeyRelease>", self._on_carta_editada)

        # Fila 4: Botones de acción
        panel_btns = ctk.CTkFrame(panel_detalle, fg_color="transparent")
        panel_btns.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 12))
        panel_btns.grid_columnconfigure(0, weight=1)
        panel_btns.grid_columnconfigure(1, weight=1)

        self.btn_copiar_carta = ctk.CTkButton(
            panel_btns,
            text="📋 Copiar carta",
            height=34,
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=self._copiar_carta
        )
        self.btn_copiar_carta.grid(row=0, column=0, sticky="ew", padx=(0, 5), pady=(0, 6))

        self.btn_abrir_aviso = ctk.CTkButton(
            panel_btns,
            text="↗ Abrir aviso",
            height=34,
            fg_color="#334155",
            hover_color="#475569",
            command=self._abrir_link_actual
        )
        self.btn_abrir_aviso.grid(row=0, column=1, sticky="ew", padx=(5, 0), pady=(0, 6))

        self.btn_guardar_carta = ctk.CTkButton(
            panel_btns,
            text="💾 Guardar carta",
            height=34,
            fg_color="#475569",
            hover_color="#64748b",
            command=self._guardar_carta_actual
        )
        self.btn_guardar_carta.grid(row=1, column=0, sticky="ew", padx=(0, 5))

        self.btn_marcar_postulada = ctk.CTkButton(
            panel_btns,
            text="✓ Marcar como Postulada",
            height=34,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#16a34a",
            hover_color="#15803d",
            command=self._marcar_postulada_actual
        )
        self.btn_marcar_postulada.grid(row=1, column=1, sticky="ew", padx=(5, 0))

        # --- CONSOLA DE LOGS EN VIVO ---
        panel_log = ctk.CTkFrame(self, corner_radius=10, fg_color="#1e293b")
        panel_log.pack(fill="x", padx=16, pady=(5, 12))

        ctk.CTkLabel(
            panel_log,
            text="Actividad en vivo",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#94a3b8"
        ).pack(anchor="w", padx=14, pady=(7, 2))

        self.txt_log = ctk.CTkTextbox(
            panel_log,
            height=115,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color="#0f172a",
            text_color="#e2e8f0"
        )
        self.txt_log.pack(fill="x", padx=14, pady=(0, 9))
        self.txt_log.configure(state="disabled")

    def _refrescar_estado_perfil(self):
        llamadas_hoy = obtener_uso_ia_hoy()
        color_badge = "#fbbf24" if llamadas_hoy >= LIMITE_REFERENCIA_IA_DIARIO else "#38bdf8"
        self.lbl_contador_ia.configure(
            text=f"Uso IA hoy: {llamadas_hoy} llamadas",
            text_color=color_badge
        )

        try:
            perfil = cargar_perfil()
            self.lbl_titulo_perfil.configure(text=f"Candidato: {perfil.nombre}")
            self.lbl_subtitulo_perfil.configure(
                text=f"Objetivo: {perfil.puesto_buscado}  |  Score mín: {perfil.score_minimo}"
            )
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

    def _procesar_cola_logs(self):
        while not self.cola_logs.empty():
            linea = self.cola_logs.get_nowait()
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", linea + "\n")
            self.txt_log.see("end")
            self.txt_log.configure(state="disabled")
        self.after(100, self._procesar_cola_logs)

    def _actualizar_progreso_seguro(self, porcentaje: int, texto: str):
        self.after(0, lambda: self._aplicar_progreso(porcentaje, texto))

    def _aplicar_progreso(self, porcentaje: int, texto: str):
        self.barra_progreso.set(porcentaje / 100.0)
        self.lbl_estado_progreso.configure(text=f"{texto} ({porcentaje}%)")

    def _iniciar_ejecucion(self):
        if self.en_ejecucion:
            return

        try:
            perfil = cargar_perfil()
        except ErrorPerfil as e:
            messagebox.showerror("Configuración incompleta", traducir_error_amigable(e))
            return

        self.en_ejecucion = True
        self.btn_ejecutar.configure(state="disabled", text="Ejecutando...")
        self.switch_dry_run.configure(state="disabled")
        self.barra_progreso.set(0.02)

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
        self.btn_ejecutar.configure(state="normal", text="▶  Ejecutar búsqueda")
        self.switch_dry_run.configure(state="normal")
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
        messagebox.showinfo(titulo, detalle)

    def _finalizar_ejecucion_error(self, mensaje_amigable: str):
        self.en_ejecucion = False
        self.btn_ejecutar.configure(state="normal", text="▶  Ejecutar búsqueda")
        self.switch_dry_run.configure(state="normal")
        self.lbl_estado_progreso.configure(text="Ejecución detenida por un error.")
        messagebox.showerror("Atención", mensaje_amigable)

    # --- CARGA, FILTROS, BÚSQUEDA Y ORDENAMIENTO ---

    def _cargar_tabla_asincrono(self):
        try:
            perfil = cargar_perfil()
        except ErrorPerfil:
            return
        threading.Thread(target=self._cargar_tabla_directo, args=(perfil,), daemon=True).start()

    def _cargar_tabla_directo(self, perfil):
        try:
            creds = obtener_credenciales_google(perfil)
            sheets = GestorSheets(creds, perfil)
            ofertas = sheets.obtener_ofertas_recientes(limite=500)
            self.after(0, lambda: self._poblar_ofertas(ofertas))
        except Exception as e:
            logger.warning(f"No se pudo actualizar la tabla visual: {e}")

    def _poblar_ofertas(self, ofertas: list[dict]):
        self.todas_ofertas = ofertas
        self.ofertas_por_row = {of["row_num"]: of for of in ofertas}
        self._aplicar_filtros(seleccionar_primera_si_falta=True)

    def _limpiar_filtros(self):
        self.var_filtro_estado.set("Todos")
        self.entry_buscar.delete(0, "end")
        self._aplicar_filtros()

    def _ordenar_por_columna(self, columna: str):
        if self.columna_orden == columna:
            self.orden_desc = not self.orden_desc
        else:
            self.columna_orden = columna
            self.orden_desc = columna in ("score", "id")
        self._aplicar_filtros()

    def _clave_orden(self, oferta: dict):
        col = self.columna_orden
        if col == "score":
            num = parsear_score(oferta.get("score", ""))
            return (0 if num is not None else 1, num if num is not None else -1)
        if col == "id":
            raw = str(oferta.get("id", "")).strip()
            if raw.isdigit():
                return (0, int(raw))
            return (1, raw.lower())
        return str(oferta.get(col, "")).strip().lower()

    def _aplicar_filtros(
        self,
        seleccionar_row: int | None = None,
        seleccionar_primera_si_falta: bool = False
    ):
        filtro_estado = self.var_filtro_estado.get().strip().lower()
        query = self.entry_buscar.get().strip().lower()

        filtradas = []
        for of in self.todas_ofertas:
            if filtro_estado != "todos":
                if of.get("estado", "").strip().lower() != filtro_estado:
                    continue

            if query:
                bolsa = " ".join([
                    of.get("id", ""),
                    of.get("puesto", ""),
                    of.get("empresa", ""),
                    of.get("fuente", ""),
                    of.get("email", ""),
                    of.get("estado", ""),
                ]).lower()
                if query not in bolsa:
                    continue

            filtradas.append(of)

        if self.columna_orden:
            filtradas.sort(key=self._clave_orden, reverse=self.orden_desc)

        for col in ETIQUETAS_COLUMNAS:
            base = ETIQUETAS_COLUMNAS[col]
            if col == self.columna_orden:
                flecha = " ▼" if self.orden_desc else " ▲"
                self.tabla.heading(col, text=f"{base}{flecha}")
            else:
                self.tabla.heading(col, text=base)

        self._actualizando_tabla = True
        try:
            for item in self.tabla.get_children():
                self.tabla.delete(item)

            for of in filtradas:
                score_num = parsear_score(of.get("score", ""))
                tag, _, _ = estilo_por_score(score_num)
                score_txt = f"{score_num}%" if score_num is not None else "-"
                self.tabla.insert(
                    "",
                    "end",
                    iid=str(of["row_num"]),
                    values=(of["id"], of["puesto"], of["empresa"], score_txt, of["estado"]),
                    tags=(tag,)
                )
        finally:
            self._actualizando_tabla = False

        total = len(self.todas_ofertas)
        visibles = len(filtradas)
        if filtro_estado != "todos" or query:
            self.lbl_total_filas.configure(text=f"Mostrando {visibles} de {total} ofertas")
        else:
            self.lbl_total_filas.configure(text=f"{total} ofertas cargadas")

        hijos = self.tabla.get_children()
        if not hijos:
            if not self.carta_modificada:
                self._limpiar_panel_detalle()
            return

        if seleccionar_row is not None and str(seleccionar_row) in hijos:
            self._seleccionar_iid(str(seleccionar_row))
            return

        if (
            self.oferta_seleccionada_row is not None
            and str(self.oferta_seleccionada_row) in hijos
        ):
            self._actualizando_tabla = True
            try:
                self.tabla.selection_set(str(self.oferta_seleccionada_row))
            finally:
                self._actualizando_tabla = False
            if not self.carta_modificada:
                self._mostrar_oferta_en_panel(self.oferta_seleccionada_row)
            return

        if seleccionar_primera_si_falta or not self.carta_modificada:
            self._seleccionar_iid(hijos[0])

    def _seleccionar_iid(self, iid: str):
        self._actualizando_tabla = True
        try:
            self.tabla.selection_set(iid)
            self.tabla.see(iid)
        finally:
            self._actualizando_tabla = False
        self._mostrar_oferta_en_panel(int(iid))

    # --- PANEL LATERAL DE DETALLE Y ACCIONES ---

    def _on_seleccionar_fila(self, _event):
        if self._actualizando_tabla:
            return
        seleccion = self.tabla.selection()
        if not seleccion:
            return

        nuevo_row = int(seleccion[0])
        if nuevo_row == self.oferta_seleccionada_row:
            return

        if self.carta_modificada and self.oferta_seleccionada_row is not None:
            guardar = messagebox.askyesno(
                "Cambios sin guardar",
                "Modificaste la carta de la oferta anterior.\n"
                "¿Querés guardarla en Google Sheets antes de cambiar?"
            )
            if guardar:
                texto_anterior = self.txt_carta.get("1.0", "end-1c")
                self._guardar_carta_asincrono(self.oferta_seleccionada_row, texto_anterior)

        self._mostrar_oferta_en_panel(nuevo_row)

    def _limpiar_panel_detalle(self):
        self.oferta_seleccionada_row = None
        self.carta_modificada = False

        self.lbl_det_puesto.configure(text="Seleccioná una oferta de la tabla")
        self.lbl_det_empresa.configure(text="Hacé clic en una fila para ver y editar su carta.")
        self.lbl_det_score.configure(text="Score: -", fg_color="#334155", text_color="#cbd5e1")
        self.lbl_det_estado.configure(text="Estado: -")
        self.lbl_det_fecha_post.configure(text="")
        self.lbl_det_meta.configure(text="")
        self.lbl_det_seguimiento.configure(text="")
        self.lbl_det_seguimiento.grid_remove()

        self._cargando_detalle = True
        self.txt_carta.configure(state="normal")
        self.txt_carta.delete("1.0", "end")
        self.txt_carta.configure(state="disabled")
        self._cargando_detalle = False
        self.lbl_det_carta_info.configure(text="0 palabras", text_color="#94a3b8")

        self.btn_copiar_carta.configure(state="disabled", text="📋 Copiar carta", fg_color="#2563eb")
        self.btn_abrir_aviso.configure(state="disabled")
        self.btn_guardar_carta.configure(state="disabled")
        self.btn_marcar_postulada.configure(
            state="disabled",
            text="✓ Marcar como Postulada",
            fg_color="#16a34a"
        )

    def _mostrar_oferta_en_panel(self, row_num: int):
        oferta = self.ofertas_por_row.get(row_num)
        if not oferta:
            self._limpiar_panel_detalle()
            return

        self.oferta_seleccionada_row = row_num
        self.carta_modificada = False

        puesto = oferta.get("puesto") or "(Sin título)"
        empresa = oferta.get("empresa") or "(Empresa no especificada)"
        self.lbl_det_puesto.configure(text=puesto)
        self.lbl_det_empresa.configure(text=empresa)

        score_num = parsear_score(oferta.get("score", ""))
        _, badge_bg, badge_fg = estilo_por_score(score_num)
        score_txt = f"Score: {score_num}%" if score_num is not None else "Score: -"
        self.lbl_det_score.configure(text=score_txt, fg_color=badge_bg, text_color=badge_fg)

        estado = oferta.get("estado") or "Sin estado"
        self.lbl_det_estado.configure(text=estado)

        fecha_post = oferta.get("fecha_postulacion", "").strip()
        self.lbl_det_fecha_post.configure(
            text=f"Postulada: {fecha_post}" if fecha_post else ""
        )

        fuente = oferta.get("fuente") or "Sin fuente"
        fecha_aviso = oferta.get("fecha") or "-"
        email = oferta.get("email", "").strip()
        canal = f"Email: {email}" if email else "Canal: Portal externo"
        self.lbl_det_meta.configure(text=f"{fuente}  •  {fecha_aviso}  •  {canal}")

        seguimiento = oferta.get("seguimiento", "").strip()
        if seguimiento:
            texto_seg = seguimiento if len(seguimiento) <= 220 else seguimiento[:217] + "..."
            self.lbl_det_seguimiento.configure(text=texto_seg)
            self.lbl_det_seguimiento.grid()
        else:
            self.lbl_det_seguimiento.configure(text="")
            self.lbl_det_seguimiento.grid_remove()

        self._cargando_detalle = True
        self.txt_carta.configure(state="normal")
        self.txt_carta.delete("1.0", "end")
        self.txt_carta.insert("1.0", oferta.get("carta", ""))
        self._cargando_detalle = False
        self._actualizar_info_carta()

        tiene_link = bool(oferta.get("link", "").strip())
        self.btn_abrir_aviso.configure(state="normal" if tiene_link else "disabled")
        self.btn_copiar_carta.configure(state="normal", text="📋 Copiar carta", fg_color="#2563eb")
        self._actualizar_botones_sheets(estado)

    def _actualizar_botones_sheets(self, estado: str):
        if self.guardando_sheets or self.oferta_seleccionada_row is None:
            self.btn_guardar_carta.configure(state="disabled")
            self.btn_marcar_postulada.configure(state="disabled")
            return

        self.btn_guardar_carta.configure(state="normal")
        if estado.strip().lower() == "postulada":
            self.btn_marcar_postulada.configure(
                state="normal",
                text="✓ Actualizar Postulada",
                fg_color="#334155",
                hover_color="#475569"
            )
        else:
            self.btn_marcar_postulada.configure(
                state="normal",
                text="✓ Marcar como Postulada",
                fg_color="#16a34a",
                hover_color="#15803d"
            )

    def _on_carta_editada(self, _event=None):
        if self._cargando_detalle or self.oferta_seleccionada_row is None:
            return
        oferta = self.ofertas_por_row.get(self.oferta_seleccionada_row)
        if not oferta:
            return
        actual = self.txt_carta.get("1.0", "end-1c")
        self.carta_modificada = actual != oferta.get("carta", "")
        self._actualizar_info_carta()

    def _actualizar_info_carta(self):
        texto = self.txt_carta.get("1.0", "end-1c").strip()
        palabras = len(texto.split()) if texto else 0
        if self.carta_modificada:
            self.lbl_det_carta_info.configure(
                text=f"{palabras} palabras • sin guardar",
                text_color="#fbbf24"
            )
        else:
            self.lbl_det_carta_info.configure(
                text=f"{palabras} palabras",
                text_color="#94a3b8"
            )

    def _copiar_carta(self):
        if self.oferta_seleccionada_row is None:
            return
        texto = self.txt_carta.get("1.0", "end-1c").strip()
        if not texto:
            self.lbl_estado_progreso.configure(text="Esta oferta todavía no tiene una carta redactada para copiar.")
            return

        self.clipboard_clear()
        self.clipboard_append(texto)
        self.update_idletasks()

        if self._job_feedback_copia is not None:
            self.after_cancel(self._job_feedback_copia)
        self.btn_copiar_carta.configure(text="✓ ¡Copiada!", fg_color="#15803d")
        self._job_feedback_copia = self.after(1600, self._restaurar_btn_copiar)

    def _restaurar_btn_copiar(self):
        self._job_feedback_copia = None
        if self.oferta_seleccionada_row is not None:
            self.btn_copiar_carta.configure(text="📋 Copiar carta", fg_color="#2563eb")

    def _abrir_link_actual(self):
        if self.oferta_seleccionada_row is None:
            return
        oferta = self.ofertas_por_row.get(self.oferta_seleccionada_row)
        if oferta and oferta.get("link"):
            webbrowser.open(oferta["link"])

    def _abrir_link_seleccionado(self, _event):
        seleccion = self.tabla.selection()
        if not seleccion:
            return
        oferta = self.ofertas_por_row.get(int(seleccion[0]))
        if oferta and oferta.get("link"):
            webbrowser.open(oferta["link"])

    def _guardar_carta_actual(self):
        if self.guardando_sheets or self.oferta_seleccionada_row is None:
            return
        carta = self.txt_carta.get("1.0", "end-1c")
        self._guardar_carta_asincrono(self.oferta_seleccionada_row, carta)

    def _guardar_carta_asincrono(self, row_num: int, carta: str):
        try:
            perfil = cargar_perfil()
        except ErrorPerfil as e:
            messagebox.showerror("Configuración incompleta", traducir_error_amigable(e))
            return

        self.guardando_sheets = True
        self.btn_guardar_carta.configure(state="disabled", text="Guardando...")
        self.btn_marcar_postulada.configure(state="disabled")
        self.lbl_estado_progreso.configure(text=f"Guardando carta en la fila {row_num} de Google Sheets...")

        def worker():
            try:
                creds = obtener_credenciales_google(perfil)
                sheets = GestorSheets(creds, perfil)
                sheets.guardar_carta(row_num, carta)
                self.after(0, lambda: self._finalizar_guardado_carta_ok(row_num, carta))
            except Exception as err:
                msg = traducir_error_amigable(err)
                logger.error(f"Error al guardar carta en fila {row_num}: {err}")
                self.after(0, lambda: self._finalizar_operacion_sheets_error(msg))

        threading.Thread(target=worker, daemon=True).start()

    def _finalizar_guardado_carta_ok(self, row_num: int, carta: str):
        self.guardando_sheets = False
        self.btn_guardar_carta.configure(text="💾 Guardar carta")

        oferta = self.ofertas_por_row.get(row_num)
        if oferta:
            oferta["carta"] = carta

        if self.oferta_seleccionada_row == row_num:
            self.carta_modificada = False
            self._actualizar_info_carta()
            estado_actual = oferta.get("estado", "") if oferta else ""
            self._actualizar_botones_sheets(estado_actual)

        id_oferta = oferta.get("id", row_num) if oferta else row_num
        self.lbl_estado_progreso.configure(text=f"Carta guardada en Google Sheets (Oferta #{id_oferta}).")

    def _marcar_postulada_actual(self):
        if self.guardando_sheets or self.oferta_seleccionada_row is None:
            return
        row_num = self.oferta_seleccionada_row
        oferta = self.ofertas_por_row.get(row_num)
        if not oferta:
            return

        if oferta.get("estado", "").strip().lower() == "postulada":
            confirmar = messagebox.askyesno(
                "Oferta ya postulada",
                f"Esta oferta ya figura como Postulada ({oferta.get('fecha_postulacion', '-')}).\n"
                "¿Querés actualizar su fecha de postulación a hoy y guardar la carta actual?"
            )
            if not confirmar:
                return

        try:
            perfil = cargar_perfil()
        except ErrorPerfil as e:
            messagebox.showerror("Configuración incompleta", traducir_error_amigable(e))
            return

        carta = self.txt_carta.get("1.0", "end-1c")
        self.guardando_sheets = True
        self.btn_guardar_carta.configure(state="disabled")
        self.btn_marcar_postulada.configure(state="disabled", text="Actualizando...")
        self.lbl_estado_progreso.configure(text=f"Marcando oferta #{oferta.get('id', row_num)} como Postulada...")

        def worker():
            try:
                creds = obtener_credenciales_google(perfil)
                sheets = GestorSheets(creds, perfil)
                fecha_guardada = sheets.marcar_como_postulada(row_num, carta=carta)
                self.after(
                    0,
                    lambda: self._finalizar_postulacion_ok(row_num, carta, fecha_guardada)
                )
            except Exception as err:
                msg = traducir_error_amigable(err)
                logger.error(f"Error al marcar fila {row_num} como Postulada: {err}")
                self.after(0, lambda: self._finalizar_operacion_sheets_error(msg))

        threading.Thread(target=worker, daemon=True).start()

    def _finalizar_postulacion_ok(self, row_num: int, carta: str, fecha_guardada: str):
        self.guardando_sheets = False
        self.btn_guardar_carta.configure(text="💾 Guardar carta")

        oferta = self.ofertas_por_row.get(row_num)
        if oferta:
            oferta["estado"] = "Postulada"
            oferta["fecha_postulacion"] = fecha_guardada
            oferta["carta"] = carta

        if self.oferta_seleccionada_row == row_num:
            self.carta_modificada = False

        id_oferta = oferta.get("id", row_num) if oferta else row_num
        self.lbl_estado_progreso.configure(
            text=f"Oferta #{id_oferta} marcada como Postulada ({fecha_guardada})."
        )
        self._aplicar_filtros(seleccionar_primera_si_falta=True)

    def _finalizar_operacion_sheets_error(self, mensaje_amigable: str):
        self.guardando_sheets = False
        self.btn_guardar_carta.configure(text="💾 Guardar carta")
        oferta = self.ofertas_por_row.get(self.oferta_seleccionada_row) if self.oferta_seleccionada_row else None
        estado_actual = oferta.get("estado", "") if oferta else ""
        self._actualizar_botones_sheets(estado_actual)
        self.lbl_estado_progreso.configure(text="No se pudieron guardar los cambios en Google Sheets.")
        messagebox.showerror("Error al actualizar Sheets", mensaje_amigable)


if __name__ == "__main__":
    app = BuscadorEmpleoApp()
    app.mainloop()