import time
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from config import logger
from perfil import Perfil
from datetime import datetime

class GestorSheets:
    def __init__(self, creds, perfil: Perfil):
        self.service = build("sheets", "v4", credentials=creds)
        self.sheet_id = perfil.spreadsheet_id
        self.sheet_name = perfil.sheet_name

    def _ejecutar_con_reintentos(self, request, max_reintentos=3):
        for intento in range(max_reintentos):
            try:
                return request.execute()
            except HttpError as e:
                if e.resp.status == 429 and intento < max_reintentos - 1:
                    espera = 2 ** (intento + 1)
                    logger.warning(f"Límite de tasa en Sheets (429). Reintentando en {espera}s...")
                    time.sleep(espera)
                else:
                    raise

    def obtener_links_existentes(self) -> tuple[set[str], int]:
        rango = f"{self.sheet_name}!A2:F"
        request = self.service.spreadsheets().values().get(
            spreadsheetId=self.sheet_id,
            range=rango
        )
        resultado = self._ejecutar_con_reintentos(request)
        filas = resultado.get("values", [])

        links = set()
        ultimo_id = 0

        for fila in filas:
            if len(fila) > 0 and fila[0].isdigit():
                ultimo_id = max(ultimo_id, int(fila[0]))
            if len(fila) > 5 and fila[5].strip():
                links.add(fila[5].strip())

        logger.info(f"Sheets: {len(links)} ofertas existentes encontradas (Último ID: {ultimo_id}).")
        return links, ultimo_id

    def agregar_ofertas_nuevas(self, ofertas: list[dict]) -> int:
        if not ofertas:
            logger.info("No hay ofertas nuevas para guardar en Google Sheets.")
            return 0

        links_existentes, ultimo_id = self.obtener_links_existentes()
        filas_a_insertar = []
        id_actual = ultimo_id

        for oferta in ofertas:
            link = oferta["link"].strip()
            if not link or link in links_existentes:
                continue

            id_actual += 1
            links_existentes.add(link)

            fila = [
                str(id_actual),                     # A: ID
                oferta.get("fecha", ""),            # B: Fecha
                oferta.get("fuente", ""),           # C: Fuente
                oferta.get("empresa", "A revisar"), # D: Empresa
                oferta.get("puesto", ""),           # E: Puesto
                link,                               # F: Link
                oferta.get("descripcion", ""),      # G: Descripción
                "",                                 # H: Email contacto
                "",                                 # I: Score
                "Nueva",                            # J: Estado
                "",                                 # K: Carta
                "",                                 # L: Fecha postulación
                ""                                  # M: Seguimiento
            ]
            filas_a_insertar.append(fila)

        if not filas_a_insertar:
            logger.info("Todas las ofertas extraídas ya estaban registradas (0 nuevas).")
            return 0

        rango = f"{self.sheet_name}!A:M"
        cuerpo = {"values": filas_a_insertar}
        request = self.service.spreadsheets().values().append(
            spreadsheetId=self.sheet_id,
            range=rango,
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body=cuerpo
        )
        self._ejecutar_con_reintentos(request)
        logger.info(f"Se guardaron {len(filas_a_insertar)} ofertas nuevas en Google Sheets.")
        return len(filas_a_insertar)

    def obtener_ofertas_por_estado(
        self, estado: str, mas_recientes_primero: bool = False
    ) -> list[dict]:
        rango = f"{self.sheet_name}!A2:M"
        request = self.service.spreadsheets().values().get(
            spreadsheetId=self.sheet_id,
            range=rango
        )
        resultado = self._ejecutar_con_reintentos(request)
        filas = resultado.get("values", [])

        ofertas = []
        estado_objetivo = estado.strip()

        for idx, fila in enumerate(filas, start=2):
            fila_completa = fila + [""] * max(0, 13 - len(fila))
            estado_fila = str(fila_completa[9]).strip()

            if estado_fila == estado_objetivo:
                ofertas.append({
                    "row_num": idx,
                    "id": fila_completa[0],
                    "fecha": fila_completa[1],
                    "fuente": fila_completa[2],
                    "empresa": fila_completa[3],
                    "puesto": fila_completa[4],
                    "link": fila_completa[5],
                    "descripcion": fila_completa[6],
                    "email_contacto": fila_completa[7],
                    "score": fila_completa[8],
                    "estado": fila_completa[9],
                    "carta": fila_completa[10],
                    "fecha_postulacion": fila_completa[11],
                    "seguimiento": fila_completa[12],
                })

        if mas_recientes_primero:
            ofertas.sort(
                key=lambda o: (str(o.get("fecha", "")), o["row_num"]),
                reverse=True
            )

        return ofertas

    def actualizar_evaluacion(self, row_num: int, email_contacto: str, score: int, estado: str, nota_seguimiento: str):
        data = [
            {
                "range": f"{self.sheet_name}!H{row_num}:J{row_num}",
                "values": [[email_contacto, score, estado]]
            },
            {
                "range": f"{self.sheet_name}!M{row_num}",
                "values": [[nota_seguimiento]]
            }
        ]
        body = {"valueInputOption": "USER_ENTERED", "data": data}
        request = self.service.spreadsheets().values().batchUpdate(
            spreadsheetId=self.sheet_id,
            body=body
        )
        self._ejecutar_con_reintentos(request)

    def guardar_carta(self, row_num: int, carta: str):
        rango = f"{self.sheet_name}!J{row_num}:K{row_num}"
        body = {"values": [["Lista para postular", carta]]}
        request = self.service.spreadsheets().values().update(
            spreadsheetId=self.sheet_id,
            range=rango,
            valueInputOption="USER_ENTERED",
            body=body
        )
        self._ejecutar_con_reintentos(request)

    def marcar_como_postulada(self, row_num: int, fecha_postulacion: str, nota_extra: str):
        data = [
            {
                "range": f"{self.sheet_name}!J{row_num}",
                "values": [["Postulada"]]
            },
            {
                "range": f"{self.sheet_name}!L{row_num}:M{row_num}",
                "values": [[fecha_postulacion, nota_extra]]
            }
        ]
        body = {"valueInputOption": "USER_ENTERED", "data": data}
        request = self.service.spreadsheets().values().batchUpdate(
            spreadsheetId=self.sheet_id,
            body=body
        )
        self._ejecutar_con_reintentos(request)

    def actualizar_seguimiento(self, row_num: int, nueva_nota: str):
        rango = f"{self.sheet_name}!M{row_num}"
        body = {"values": [[nueva_nota]]}
        request = self.service.spreadsheets().values().update(
            spreadsheetId=self.sheet_id,
            range=rango,
            valueInputOption="USER_ENTERED",
            body=body
        )
        self._ejecutar_con_reintentos(request)


    def obtener_ofertas_recientes(self, limite: int = 500) -> list[dict]:
        """Devuelve las últimas ofertas registradas en la planilla (de más nueva a más antigua)."""
        rango = f"{self.sheet_name}!A2:M"
        request = self.service.spreadsheets().values().get(
            spreadsheetId=self.sheet_id,
            range=rango
        )
        resultado = self._ejecutar_con_reintentos(request)
        filas = resultado.get("values", [])

        ofertas = []
        for idx, fila in enumerate(filas, start=2):
            faltantes = max(0, 13 - len(fila))
            fila_completa = fila + [""] * faltantes
            ofertas.append({
                "row_num": idx,
                "id": str(fila_completa[0]),
                "fecha": str(fila_completa[1]),
                "fuente": str(fila_completa[2]),
                "empresa": str(fila_completa[3]),
                "puesto": str(fila_completa[4]),
                "link": str(fila_completa[5]),
                "descripcion": str(fila_completa[6]),
                "email": str(fila_completa[7]),
                "score": str(fila_completa[8]),
                "estado": str(fila_completa[9]),
                "carta": str(fila_completa[10]),
                "fecha_postulacion": str(fila_completa[11]),
                "seguimiento": str(fila_completa[12]),
            })

        ofertas.sort(key=lambda o: (str(o.get("fecha", "")), o["row_num"]), reverse=True)
        return ofertas[:limite]


    def guardar_carta(self, row_num: int, carta: str) -> None:
        """Guarda la carta editada en la columna K sin interpretar fórmulas ni borrar saltos de línea."""
        request = self.service.spreadsheets().values().update(
            spreadsheetId=self.sheet_id,
            range=f"{self.sheet_name}!K{row_num}",
            valueInputOption="RAW",
            body={"values": [[carta]]}
        )
        self._ejecutar_con_reintentos(request)

    def marcar_como_postulada(
        self,
        row_num: int,
        carta: str | None = None,
        fecha_postulacion: str | None = None
    ) -> str:
        """Actualiza Estado (J), Fecha postulación (L) y opcionalmente Carta (K) en una sola llamada."""
        fecha = fecha_postulacion or datetime.now().strftime("%Y-%m-%d")
        data = [
            {"range": f"{self.sheet_name}!J{row_num}", "values": [["Postulada"]]},
            {"range": f"{self.sheet_name}!L{row_num}", "values": [[fecha]]},
        ]
        if carta is not None:
            data.append({"range": f"{self.sheet_name}!K{row_num}", "values": [[carta]]})

        request = self.service.spreadsheets().values().batchUpdate(
            spreadsheetId=self.sheet_id,
            body={"valueInputOption": "RAW", "data": data}
        )
        self._ejecutar_con_reintentos(request)
        return fecha