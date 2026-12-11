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

        # Perfil maestro
        ctk.CTkLabel(
            scroll,
            text="Perfil Maestro (experiencia real, estudios, habilidades y puestos a descartar):",
            font=ctk.CTkFont(size=12)
        ).pack(anchor="w", pady=(10, 4))
        self.txt_maestro = ctk.CTkTextbox(scroll, height=160)
        self.txt_maestro.pack(fill="x", pady=(0, 12))

        # Selectores de archivos (CV PDF y credentials.json)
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
        maestro = self.txt_maestro.get("1.0", "end").strip()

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
        self.geometry("1040x720")
        self.minsize(900, 620)

        self.en_ejecucion = False
        self.cola_logs = queue.Queue()
        self.links_por_item = {}

        # Conectar logger del motor a nuestra cola visual
        handler_gui = ColaLogsHandler(self.cola_logs)
        logger.addHandler(handler_gui)

        self._construir_interfaz()
        self._refrescar_estado_perfil()
        self.after(100, self._procesar_cola_logs)

        # Cargar ofertas existentes en segundo plano al abrir si el perfil está listo
        self.after(400, self._cargar_tabla_asincrono)

    def _construir_interfaz(self):
        # --- BARRA SUPERIOR ---
        top_bar = ctk.CTkFrame(self, corner_radius=10, fg_color="#1e293b")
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
            text_color="#94a3b8"
        )
        self.lbl_subtitulo_perfil.pack(anchor="w")

        # Controles derechos de la barra superior
        controles_der = ctk.CTkFrame(top_bar, fg_color="transparent")
        controles_der.pack(side="right", padx=16, pady=12)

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
        panel_accion.pack(fill="x", padx=16, pady=6)

        fila_controles = ctk.CTkFrame(panel_accion, fg_color="transparent")
        fila_controles.pack(fill="x", padx=16, pady=(12, 8))

        self.btn_ejecutar = ctk.CTkButton(
            fila_controles,
            text="▶  Ejecutar búsqueda",
            width=190,
            height=38,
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

        self.barra_progreso = ctk.CTkProgressBar(fila_prog, height=10)
        self.barra_progreso.set(0)
        self.barra_progreso.pack(fill="x")

        # --- TABLA DE OFERTAS ---
        panel_tabla = ctk.CTkFrame(self, corner_radius=10, fg_color="#1e293b")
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
        estilo.map("Dark.Treeview", background=[("selected", "#2563eb")])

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

        scroll_y = ttk.Scrollbar(cont_tree, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=scroll_y.set)

        self.tabla.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")
        self.tabla.bind("<Double-1>", self._abrir_link_seleccionado)

        # --- CONSOLA DE LOGS EN VIVO ---
        panel_log = ctk.CTkFrame(self, corner_radius=10, fg_color="#1e293b")
        panel_log.pack(fill="x", padx=16, pady=(6, 14))

        ctk.CTkLabel(
            panel_log,
            text="Actividad en vivo",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#94a3b8"
        ).pack(anchor="w", padx=14, pady=(8, 2))

        self.txt_log = ctk.CTkTextbox(
            panel_log,
            height=135,
            font=ctk.CTkFont(family="Consolas", size=11),
            fg_color="#0f172a",
            text_color="#e2e8f0"
        )
        self.txt_log.pack(fill="x", padx=14, pady=(0, 10))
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
            ofertas = sheets.obtener_ofertas_recientes(limite=100)
            self.after(0, lambda: self._poblar_tabla(ofertas))
        except Exception as e:
            logger.warning(f"No se pudo actualizar la tabla visual: {e}")

    def _poblar_tabla(self, ofertas: list[dict]):
        for item in self.tabla.get_children():
            self.tabla.delete(item)
        self.links_por_item.clear()

        for of in ofertas:
            score_txt = f"{of['score']}%" if str(of["score"]).strip() else "-"
            item_id = self.tabla.insert(
                "",
                "end",
                values=(of["id"], of["puesto"], of["empresa"], score_txt, of["estado"])
            )
            if of.get("link"):
                self.links_por_item[item_id] = of["link"]

        self.lbl_total_filas.configure(text=f"{len(ofertas)} ofertas cargadas")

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