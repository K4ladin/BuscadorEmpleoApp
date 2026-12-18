import os
import threading
import time
import base64
import mimetypes
from datetime import datetime
from urllib.parse import urlparse, parse_qs, unquote
from email.message import EmailMessage
from bs4 import BeautifulSoup

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from config import CREDENTIALS_FILE, SCOPES, logger
from perfil import Perfil


_auth_lock = threading.Lock()


def _eliminar_token_si_existe(token_path: str, nombre_perfil: str) -> None:
    """Elimina un token_gmail.json vencido o ilegible sin interrumpir el flujo."""
    if os.path.exists(token_path):
        try:
            os.remove(token_path)
            logger.info(
                f"[{nombre_perfil}] Se eliminó el token anterior ({os.path.basename(token_path)})."
            )
        except OSError as err:
            logger.warning(f"[{nombre_perfil}] No se pudo borrar {token_path}: {err}")


def obtener_credenciales_google(perfil):
    """Carga, refresca o regenera credenciales OAuth de Google para el perfil."""
    token_path = os.path.join(perfil.carpeta, "token_gmail.json")

    with _auth_lock:
        creds = None

        if os.path.exists(token_path):
            try:
                creds = Credentials.from_authorized_user_file(token_path, SCOPES)
            except (ValueError, OSError) as err:
                logger.warning(
                    f"[{perfil.nombre}] token_gmail.json está dañado o ilegible ({err}). Se regenerará."
                )
                _eliminar_token_si_existe(token_path, perfil.nombre)
                creds = None

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                try:
                    logger.info(f"[{perfil.nombre}] Refrescando token de acceso de Google...")
                    creds.refresh(Request())
                except RefreshError as err:
                    if "invalid_grant" in str(err).lower():
                        logger.warning(
                            f"[{perfil.nombre}] Token vencido o revocado (invalid_grant). "
                            "Borrando token_gmail.json y abriendo el navegador para re-autorizar..."
                        )
                        _eliminar_token_si_existe(token_path, perfil.nombre)
                        creds = None
                    else:
                        raise
            elif creds is not None:
                # Si quedó un token guardado sin refresh_token utilizable, se descarta
                _eliminar_token_si_existe(token_path, perfil.nombre)
                creds = None

            if not creds or not creds.valid:
                if not os.path.exists(CREDENTIALS_FILE):
                    raise FileNotFoundError(
                        f"Falta el archivo '{os.path.basename(CREDENTIALS_FILE)}' en la carpeta principal del programa."
                    )

                logger.info(
                    f"[{perfil.nombre}] Abriendo el navegador para iniciar sesión en Google..."
                )
                flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
                creds = flow.run_local_server(
                    port=0,
                    access_type="offline",
                    prompt="consent",
                )

            os.makedirs(perfil.carpeta, exist_ok=True)
            with open(token_path, "w", encoding="utf-8") as token_file:
                token_file.write(creds.to_json())
            logger.info(f"[{perfil.nombre}] Token de Google guardado en {token_path}.")

        return creds


class LectorGmail:
    DOMINIOS_IGNORADOS = (
        "unsubscribe", "preferences", "help", "privacy", "terms",
        "support", "settings", "account", "login", "signup",
        "facebook.com", "twitter.com", "instagram.com", "youtube.com",
        "play.google.com", "apps.apple.com"
    )

    PATRONES_OFERTA = (
        "/jobs/view/",
        "/job/",
        "/empleos/",
        "/ofertas-de-trabajo/",
        "/oferta/",
        "viewjob",
        "rc/clk",
        "/vacante",
    )

    def __init__(self, creds, perfil: Perfil):
        self.service = build("gmail", "v1", credentials=creds)
        self.perfil = perfil
        self._mi_email = None

    def _ejecutar_con_reintentos(self, request, max_reintentos=3):
        for intento in range(max_reintentos):
            try:
                return request.execute()
            except HttpError as e:
                if e.resp.status == 429 and intento < max_reintentos - 1:
                    espera = 2 ** (intento + 1)
                    logger.warning(f"Límite de tasa en Gmail (429). Reintentando en {espera}s...")
                    time.sleep(espera)
                else:
                    raise

    def obtener_mi_email(self) -> str:
        if not self._mi_email:
            perfil_gmail = self._ejecutar_con_reintentos(self.service.users().getProfile(userId="me"))
            self._mi_email = perfil_gmail.get("emailAddress", "")
        return self._mi_email

    def obtener_o_crear_etiqueta(self, nombre_etiqueta: str) -> str:
        res = self._ejecutar_con_reintentos(self.service.users().labels().list(userId="me"))
        for label in res.get("labels", []):
            if label["name"].lower() == nombre_etiqueta.lower():
                return label["id"]

        logger.info(f"Creando etiqueta '{nombre_etiqueta}' en Gmail...")
        nueva = self._ejecutar_con_reintentos(
            self.service.users().labels().create(
                userId="me",
                body={
                    "name": nombre_etiqueta,
                    "labelListVisibility": "labelShow",
                    "messageListVisibility": "show"
                }
            )
        )
        return nueva["id"]

    def _decodificar_cuerpo(self, payload: dict) -> tuple[str, str]:
        html = ""
        texto = ""
        if "parts" in payload:
            for part in payload["parts"]:
                h, t = self._decodificar_cuerpo(part)
                html += h
                texto += t
        else:
            mime_type = payload.get("mimeType", "")
            data = payload.get("body", {}).get("data", "")
            if data:
                decodificado = base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
                if mime_type == "text/html":
                    html += decodificado
                elif mime_type == "text/plain":
                    texto += decodificado
        return html, texto

    def _limpiar_link(self, url_cruda: str) -> str:
        url = url_cruda.strip()
        if not url.startswith("http"):
            return ""

        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        for clave_redir in ("url", "u", "dest", "redirect"):
            if clave_redir in params and params[clave_redir][0].startswith("http"):
                url = unquote(params[clave_redir][0])
                break

        if "indeed.com" in url and "jk=" in url:
            parsed_indeed = urlparse(url)
            jk = parse_qs(parsed_indeed.query).get("jk", [""])[0]
            if jk:
                return f"{parsed_indeed.scheme}://{parsed_indeed.netloc}/viewjob?jk={jk}"

        return url.split("?")[0].rstrip("/")

    def _detectar_fuente(self, remitente: str, link: str) -> str:
        texto = f"{remitente} {link}".lower()
        if "linkedin" in texto:
            return "LinkedIn"
        if "indeed" in texto:
            return "Indeed"
        if "computrabajo" in texto:
            return "Computrabajo"
        if "bumeran" in texto:
            return "Bumeran"
        if "zonajobs" in texto:
            return "ZonaJobs"
        if "getonbrd" in texto or "get on board" in texto:
            return "Get on Board"
        return "Alerta Email"

    def _extraer_ofertas_de_html(self, html: str, texto_plano: str, remitente: str, fecha_str: str) -> list[dict]:
        ofertas = []
        links_vistos_en_mail = set()

        if html:
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style", "head"]):
                tag.decompose()

            for a in soup.find_all("a", href=True):
                href = a["href"]
                link_limpio = self._limpiar_link(href)
                if not link_limpio or link_limpio in links_vistos_en_mail:
                    continue

                link_lower = link_limpio.lower()
                if any(ign in link_lower for ign in self.DOMINIOS_IGNORADOS):
                    continue

                es_oferta = any(pat in link_lower for pat in self.PATRONES_OFERTA)
                texto_enlace = " ".join(a.get_text(" ", strip=True).split())

                if not es_oferta or len(texto_enlace) < 4:
                    continue
                if texto_enlace.lower() in ("ver oferta", "postularme", "ver más", "apply", "view job", "ver empleo"):
                    contenedor = a.find_parent(["tr", "div", "td", "li"])
                    texto_contenedor = " ".join(contenedor.get_text(" | ", strip=True).split()) if contenedor else ""
                    if len(texto_contenedor) > 10:
                        texto_enlace = texto_contenedor[:120]
                    else:
                        continue

                links_vistos_en_mail.add(link_limpio)

                contenedor = a.find_parent(["tr", "div", "td", "li"])
                contexto = ""
                if contenedor:
                    contexto = " ".join(contenedor.get_text(" | ", strip=True).split())

                fuente = self._detectar_fuente(remitente, link_limpio)
                partes = [p.strip() for p in contexto.split("|") if p.strip()]
                puesto = texto_enlace[:150]
                empresa = "A revisar"
                if len(partes) >= 2:
                    if partes[0] != puesto and len(partes[0]) > 3:
                        empresa = partes[0][:100]
                    else:
                        empresa = partes[1][:100]

                descripcion = contexto[:1200] if contexto else texto_plano[:1200]

                ofertas.append({
                    "fecha": fecha_str,
                    "fuente": fuente,
                    "empresa": empresa,
                    "puesto": puesto,
                    "link": link_limpio,
                    "descripcion": descripcion
                })

        return ofertas

    def leer_alertas_nuevas(self, dry_run: bool = False) -> list[dict]:
        """Lee correos recientes bajo la etiqueta del perfil aún no procesados."""
        etiqueta_origen = self.perfil.gmail_label
        etiqueta_procesada = self.perfil.gmail_processed_label

        self.obtener_o_crear_etiqueta(etiqueta_origen)
        id_etiqueta_procesada = self.obtener_o_crear_etiqueta(etiqueta_procesada)

        query = f"label:{etiqueta_origen} -label:{etiqueta_procesada} newer_than:{self.perfil.dias_max_antiguedad}d"
        res = self._ejecutar_con_reintentos(
            self.service.users().messages().list(userId="me", q=query, maxResults=50)
        )
        mensajes = res.get("messages", [])

        if not mensajes:
            logger.info(
                f"No hay correos nuevos (últimos {self.perfil.dias_max_antiguedad} días) en '{etiqueta_origen}'."
            )
            return []

        logger.info(f"Se encontraron {len(mensajes)} correos recientes en '{etiqueta_origen}'. Procesando...")
        todas_las_ofertas = []

        for msg_meta in mensajes:
            msg_id = msg_meta["id"]
            msg = self._ejecutar_con_reintentos(
                self.service.users().messages().get(userId="me", id=msg_id, format="full")
            )

            headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
            asunto = headers.get("subject", "(Sin asunto)")
            remitente = headers.get("from", "")

            internal_date_ms = int(msg.get("internalDate", time.time() * 1000))
            fecha_str = datetime.fromtimestamp(internal_date_ms / 1000).strftime("%Y-%m-%d")

            html, texto_plano = self._decodificar_cuerpo(msg.get("payload", {}))
            ofertas_mail = self._extraer_ofertas_de_html(html, texto_plano, remitente, fecha_str)

            logger.info(f"Correo '{asunto[:55]}...' -> {len(ofertas_mail)} ofertas extraídas.")
            todas_las_ofertas.extend(ofertas_mail)

            # En modo simulación (dry_run) no etiquetamos el correo como procesado
            if not dry_run:
                self._ejecutar_con_reintentos(
                    self.service.users().messages().modify(
                        userId="me",
                        id=msg_id,
                        body={"addLabelIds": [id_etiqueta_procesada]}
                    )
                )

        return todas_las_ofertas

    def crear_borrador(self, destinatario: str, asunto: str, cuerpo: str, adjuntar_cv: bool = False) -> str:
        mensaje = EmailMessage()
        mensaje["To"] = destinatario
        mensaje["From"] = self.obtener_mi_email()
        mensaje["Subject"] = asunto
        mensaje.set_content(cuerpo)

        if adjuntar_cv:
            if os.path.exists(self.perfil.cv_path):
                tipo_mime, _ = mimetypes.guess_type(self.perfil.cv_path)
                maintype, subtype = (tipo_mime or "application/pdf").split("/", 1)
                with open(self.perfil.cv_path, "rb") as f:
                    datos_pdf = f.read()
                nombre_adjunto = f"CV_{self.perfil.nombre.replace(' ', '_')}.pdf"
                mensaje.add_attachment(
                    datos_pdf,
                    maintype=maintype,
                    subtype=subtype,
                    filename=nombre_adjunto
                )
            else:
                logger.warning(
                    f"ATENCIÓN: No se encontró el archivo '{self.perfil.cv_path}'. "
                    f"El borrador para {destinatario} se creó SIN adjunto."
                )

        raw_msg = base64.urlsafe_b64encode(mensaje.as_bytes()).decode("utf-8")
        borrador = self._ejecutar_con_reintentos(
            self.service.users().drafts().create(
                userId="me",
                body={"message": {"raw": raw_msg}}
            )
        )
        return borrador["id"]

    def enviar_resumen_portales(self, ofertas_portal: list[dict]):
        if not ofertas_portal:
            return

        mi_email = self.obtener_mi_email()
        hoy = datetime.now().strftime("%Y-%m-%d")
        asunto = f"[Buscador Empleo] {len(ofertas_portal)} ofertas listas para postular en portales ({hoy})"

        lineas = [
            f"Hola {self.perfil.nombre},\n",
            f"Tenés {len(ofertas_portal)} ofertas aprobadas sin email directo que requieren clic en portal:\n",
            "=" * 60 + "\n"
        ]

        for of in ofertas_portal:
            lineas.append(f"ID #{of['id']} | Score: {of['score']}/100 | Fuente: {of['fuente']}")
            lineas.append(f"Puesto: {of['puesto']}")
            lineas.append(f"Empresa: {of['empresa']}")
            lineas.append(f"Link directo: {of['link']}\n")
            lineas.append("--- CARTA LISTA PARA COPIAR Y PEGAR ---")
            lineas.append(of["carta"])
            lineas.append("\n" + "=" * 60 + "\n")

        lineas.append(
            "Recordá cambiar el Estado a 'Postulada' y cargar la 'Fecha postulación' en tu Google Sheet "
            "una vez que completes cada postulación para activar el seguimiento a los 7 días."
        )

        mensaje = EmailMessage()
        mensaje["To"] = mi_email
        mensaje["From"] = mi_email
        mensaje["Subject"] = asunto
        mensaje.set_content("\n".join(lineas))

        raw_msg = base64.urlsafe_b64encode(mensaje.as_bytes()).decode("utf-8")
        self._ejecutar_con_reintentos(
            self.service.users().messages().send(
                userId="me",
                body={"raw": raw_msg}
            )
        )
        logger.info(f"Resumen con {len(ofertas_portal)} ofertas de portal enviado a {mi_email}.")