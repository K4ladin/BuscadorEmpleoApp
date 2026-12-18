import sys
import time
import argparse
from datetime import datetime
from config import logger
from gmail_lector import obtener_credenciales_google, LectorGmail
from hojas import GestorSheets
from ia import EvaluadorIA
from perfil import Perfil, cargar_perfil, registrar_uso_ia_hoy, ErrorPerfil


def ejecutar_pipeline(
    perfil: Perfil,
    dry_run: bool = False,
    limite_eval: int = 25,
    limite_cartas: int = 15,
    on_progreso=None
) -> dict:
    """
    Motor principal desacoplado de la interfaz.
    Puede llamarse desde terminal o desde una ventana gráfica.
    """
    modo_txt = " [MODO SIMULACIÓN / DRY-RUN]" if dry_run else ""
    logger.info(f"=== INICIANDO BÚSQUEDA PARA: {perfil.nombre}{modo_txt} ===")

    if on_progreso:
        on_progreso(5, "Autenticando con Google...")

    creds = obtener_credenciales_google(perfil)
    lector = LectorGmail(creds, perfil)
    sheets = GestorSheets(creds, perfil)
    evaluador = EvaluadorIA(perfil)

    resumen = {
        "ofertas_nuevas": 0,
        "aprobadas": 0,
        "descartadas": 0,
        "cartas": 0,
        "borradores": 0,
        "avisos_portal": 0,
        "seguimientos": 0,
        "llamadas_ia": 0
    }

    # --- MÓDULO 1: RECOLECCIÓN ---
    if on_progreso:
        on_progreso(15, "Leyendo alertas nuevas en Gmail...")
    logger.info("--- MÓDULO 1: RECOLECCIÓN DE OFERTAS ---")
    ofertas_extraidas = lector.leer_alertas_nuevas(dry_run=dry_run)

    if ofertas_extraidas:
        if dry_run:
            logger.info(f"[SIMULACIÓN] Se encontraron {len(ofertas_extraidas)} ofertas (no se guardan en Sheets).")
            resumen["ofertas_nuevas"] = len(ofertas_extraidas)
        else:
            resumen["ofertas_nuevas"] = sheets.agregar_ofertas_nuevas(ofertas_extraidas)

    # --- MÓDULO 2: EVALUACIÓN CON IA ---
    if on_progreso:
        on_progreso(40, "Evaluando ofertas pendientes con IA...")
    logger.info("--- MÓDULO 2: EVALUACIÓN CON IA ---")
    ofertas_nuevas = sheets.obtener_ofertas_por_estado("Nueva", mas_recientes_primero=True)
    lote_eval = ofertas_nuevas[:limite_eval]

    for idx, oferta in enumerate(lote_eval, start=1):
        try:
            resultado = evaluador.evaluar_oferta(oferta)
            score = int(resultado["score"])
            motivo = resultado["motivo"].strip()
            email_contacto = resultado["email_contacto"].strip()
            tipo_post = "Portal externo" if resultado["postulacion_externa"] else "Email directo"

            nuevo_estado = "Evaluada" if score >= perfil.score_minimo else "Descartada"
            nota = f"[{score}/100 - {tipo_post}] {motivo}"

            if not dry_run:
                sheets.actualizar_evaluacion(
                    row_num=oferta["row_num"],
                    email_contacto=email_contacto,
                    score=score,
                    estado=nuevo_estado,
                    nota_seguimiento=nota
                )

            if nuevo_estado == "Evaluada":
                resumen["aprobadas"] += 1
            else:
                resumen["descartadas"] += 1

            logger.info(
                f"[{idx}/{len(lote_eval)}] ID {oferta['id']} | {oferta['puesto'][:35]} -> "
                f"Score: {score} ({nuevo_estado}) | {motivo}"
            )
            if idx < len(lote_eval):
                time.sleep(4.2)
        except Exception as e:
            logger.error(f"Error evaluando ID {oferta['id']}: {e}")

    # --- MÓDULO 3: REDACCIÓN DE CARTAS ---
    if on_progreso:
        on_progreso(70, "Redactando cartas personalizadas...")
    logger.info("--- MÓDULO 3: REDACCIÓN DE CARTAS ---")
    ofertas_evaluadas = sheets.obtener_ofertas_por_estado("Evaluada", mas_recientes_primero=True)
    lote_cartas = ofertas_evaluadas[:limite_cartas]

    for idx, oferta in enumerate(lote_cartas, start=1):
        try:
            carta = evaluador.redactar_carta(oferta)
            if not dry_run:
                sheets.guardar_carta(row_num=oferta["row_num"], carta=carta)
            resumen["cartas"] += 1
            logger.info(f"[{idx}/{len(lote_cartas)}] Carta lista para ID {oferta['id']} ({len(carta.split())} palabras).")
            if idx < len(lote_cartas):
                time.sleep(4.2)
        except Exception as e:
            logger.error(f"Error redactando carta para ID {oferta['id']}: {e}")

    # --- MÓDULO 4: BORRADORES Y SEGUIMIENTO ---
    if on_progreso:
        on_progreso(90, "Generando borradores y verificando seguimientos...")
    logger.info("--- MÓDULO 4: BORRADORES, AVISOS Y SEGUIMIENTO ---")
    hoy_str = datetime.now().strftime("%Y-%m-%d")
    listas = sheets.obtener_ofertas_por_estado("Lista para postular", mas_recientes_primero=True)
    ofertas_portal_para_avisar = []

    for oferta in listas:
        email_dest = oferta["email_contacto"].strip()
        if email_dest and "@" in email_dest:
            if resumen["borradores"] >= perfil.limite_borradores_diarios:
                continue
            if not dry_run:
                asunto = f"Postulación: {oferta['puesto'][:80]} - {perfil.nombre}"
                lector.crear_borrador(email_dest, asunto, oferta["carta"], adjuntar_cv=True)
                nota = f"{oferta['seguimiento']} | Borrador Gmail creado ({hoy_str})"
                sheets.marcar_como_postulada(oferta["row_num"], hoy_str, nota)
            resumen["borradores"] += 1
            logger.info(f"Borrador {'simulado' if dry_run else 'creado'} para ID {oferta['id']} -> {email_dest}")
        else:
            if "Aviso portal enviado" not in oferta["seguimiento"]:
                ofertas_portal_para_avisar.append(oferta)

    if ofertas_portal_para_avisar:
        if not dry_run:
            lector.enviar_resumen_portales(ofertas_portal_para_avisar)
            for of in ofertas_portal_para_avisar:
                nota = f"{of['seguimiento']} | Aviso portal enviado ({hoy_str})"
                sheets.actualizar_seguimiento(of["row_num"], nota)
        resumen["avisos_portal"] = len(ofertas_portal_para_avisar)

    # Seguimiento a los 7 días (de las más antiguas a las más recientes)
    postuladas = sheets.obtener_ofertas_por_estado("Postulada")
    for oferta in postuladas:
        fecha_post_str = oferta["fecha_postulacion"].strip()
        if not fecha_post_str or "Follow-up generado" in oferta["seguimiento"]:
            continue
        try:
            fecha_post = datetime.strptime(fecha_post_str, "%Y-%m-%d")
        except ValueError:
            continue

        if (datetime.now() - fecha_post).days >= 7:
            email_dest = oferta["email_contacto"].strip()
            mensaje_followup = (
                f"Estimados,\n\n"
                f"Me comunico para hacer un breve seguimiento de mi postulación para el puesto de "
                f"{oferta['puesto']} enviada el {fecha_post_str}. "
                f"Renuevo mi interés en formar parte del equipo y quedo a total disposición para "
                f"coordinar una entrevista o ampliar cualquier información de mi perfil.\n\n"
                f"Saludos cordiales,\n{perfil.nombre}"
            )
            if not dry_run:
                if email_dest and "@" in email_dest:
                    lector.crear_borrador(
                        email_dest,
                        f"Seguimiento postulación: {oferta['puesto'][:70]} - {perfil.nombre}",
                        mensaje_followup,
                        adjuntar_cv=False
                    )
                    nota = f"{oferta['seguimiento']} | Follow-up generado en Borradores ({hoy_str})"
                else:
                    nota = f"{oferta['seguimiento']} | Follow-up generado ({hoy_str}) - Contactar por portal"
                sheets.actualizar_seguimiento(oferta["row_num"], nota)
            resumen["seguimientos"] += 1

    resumen["llamadas_ia"] = evaluador.llamadas_realizadas
    if on_progreso:
        on_progreso(100, "Proceso finalizado.")
    logger.info(f"=== FINALIZADO ({perfil.nombre}) | Llamadas IA usadas: {resumen['llamadas_ia']} ===")
    registrar_uso_ia_hoy(resumen["llamadas_ia"], perfil.carpeta)
    return resumen


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Buscador de Empleo Automatizado")
    parser.add_argument("--dry-run", action="store_true", help="Ejecuta en modo simulación sin escribir en Sheets ni Gmail")
    args = parser.parse_args()

    try:
        perfil_activo = cargar_perfil()
        ejecutar_pipeline(perfil_activo, dry_run=args.dry_run)

    except ErrorPerfil as ep:
        logger.error(f"CONFIGURACIÓN INCOMPLETA: {ep}")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Error inesperado: {e}", exc_info=True)
        sys.exit(1)