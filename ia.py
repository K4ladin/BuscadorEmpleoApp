import time
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
from google.genai.errors import APIError
from config import MODELO_GEMINI, logger
from perfil import Perfil


class EvaluacionOferta(BaseModel):
    score: int = Field(
        description="Puntaje de 0 a 100 según qué tan bien encaja la oferta con el perfil y criterios del candidato."
    )
    motivo: str = Field(
        description="Explicación concisa en una sola línea (máximo 140 caracteres) justificando el puntaje."
    )
    email_contacto: str = Field(
        description="Correo electrónico de RRHH o contacto si aparece explícitamente en el texto; si no hay, cadena vacía ''."
    )
    postulacion_externa: bool = Field(
        description="True si el candidato debe postularse a través de un portal web/link externo; False si solo pide enviar CV por email."
    )


class EvaluadorIA:
    def __init__(self, perfil: Perfil):
        self.perfil = perfil
        self.client = genai.Client(api_key=perfil.gemini_api_key)
        self.modelo = MODELO_GEMINI
        self.llamadas_realizadas = 0

    def _construir_contexto_candidato(self) -> str:
        return (
            f"CANDIDATO: {self.perfil.nombre}\n"
            f"PUESTOS BUSCADOS: {self.perfil.puesto_buscado}\n"
            f"UBICACIÓN Y ZONA ACEPTADA: {self.perfil.ubicacion}\n"
            f"MODALIDAD ACEPTADA: {self.perfil.modalidad}\n\n"
            f"PERFIL DETALLADO (FORMACIÓN, EXPERIENCIA, HABILIDADES Y CRITERIOS):\n"
            f"{self.perfil.perfil_maestro}"
        )

    def _llamar_gemini_con_reintentos(
        self,
        prompt: str,
        schema=None,
        temperature: float = 0.1,
        max_reintentos: int = 4
    ):
        config_kwargs = {"temperature": temperature}
        if schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = schema

        config = types.GenerateContentConfig(**config_kwargs)

        for intento in range(max_reintentos):
            try:
                response = self.client.models.generate_content(
                    model=self.modelo,
                    contents=prompt,
                    config=config
                )
                self.llamadas_realizadas += 1
                return response
            except APIError as e:
                if e.code in (429, 500, 503, 504) and intento < max_reintentos - 1:
                    espera = (15 if e.code == 429 else 5) * (intento + 1)
                    logger.warning(f"Error temporal de Gemini ({e.code}). Reintentando en {espera}s...")
                    time.sleep(espera)
                else:
                    raise

    def evaluar_oferta(self, oferta: dict) -> dict:
        contexto = self._construir_contexto_candidato()
        prompt = f"""
Sos un selector técnico y analítico especializado en selección de personal.
Evaluá la siguiente oferta de empleo comparándola estrictamente con el perfil, ubicación, modalidad y criterios del candidato.

{contexto}

---
OFERTA A EVALUAR:
- Fuente: {oferta.get('fuente', '')}
- Empresa: {oferta.get('empresa', '')}
- Puesto: {oferta.get('puesto', '')}
- Link: {oferta.get('link', '')}
- Descripción / Contexto: {oferta.get('descripcion', '')}
---

Instrucciones:
1. Asigná un 'score' honesto de 0 a 100. Penalizá fuertemente ubicaciones fuera de la zona aceptada del candidato (salvo que la oferta indique modalidad 100% remota) y rubros explícitamente excluidos en su perfil (score menor a 25).
2. Si el puesto coincide con los puestos buscados, habilidades reales y zona/modalidad del candidato, asigná entre 65 y 95 según la afinidad.
3. Si aparece un email de contacto en el texto, extraelo en 'email_contacto'; si no, dejalo vacío "".
4. Indicá 'postulacion_externa': true si hay un link de portal de empleo, o false si solo pide mandar CV por correo.
"""
        response = self._llamar_gemini_con_reintentos(prompt, schema=EvaluacionOferta, temperature=0.1)
        return response.parsed.model_dump()

    def redactar_carta(self, oferta: dict) -> str:
        contexto = self._construir_contexto_candidato()
        prompt = f"""
Redactá un mensaje de postulación profesional en primera persona para {self.perfil.nombre} dirigido a la siguiente oferta laboral.

{contexto}

---
OFERTA DESTINO:
- Empresa: {oferta.get('empresa', '')}
- Puesto: {oferta.get('puesto', '')}
- Descripción / Contexto: {oferta.get('descripcion', '')}
---

REGLAS ESTRICTAS DE REDACCIÓN:
1. LONGITUD: Entre 120 y 180 palabras. Ni más corto ni más largo.
2. CERO INVENCIONES: Usá ÚNICAMENTE los datos, estudios, herramientas y experiencias reales mencionados en el perfil del candidato. No inventes años de experiencia, títulos recibidos ni empresas ficticias.
3. ENFOQUE RELEVANTE: Seleccioná solo los 2 o 3 puntos reales del perfil que mejor encajen con los requisitos de esta oferta.
4. TONO: Directo, profesional, claro y natural. Evitá frases vacías o exageradas.
5. FORMATO: Devolvé únicamente el cuerpo del mensaje listo para enviar (con saludo inicial breve y cierre con firma "{self.perfil.nombre}"), sin asuntos, sin corchetes tipo [completar] y sin comentarios extra.
"""
        response = self._llamar_gemini_con_reintentos(prompt, schema=None, temperature=0.3)
        return response.text.strip()