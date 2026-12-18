# Buscador de Empleo Automatizado (Python + Gmail + Sheets + Gemini + CustomTkinter)

Aplicación local de escritorio y línea de comandos en Python para automatizar la recolección, evaluación semántica, redacción de cartas personalizadas y seguimiento de postulaciones laborales con **costo cero**, privacidad de datos y supervisión humana (*human-in-the-loop*).

---

## Características Principales

- **Arquitectura desacoplada del perfil (`perfil/`):** Toda la configuración personal, CV en PDF, claves de API y tokens OAuth viven aislados fuera del código fuente. Cualquier usuario puede descargar el proyecto y cargar sus datos sin tocar Python.
- **Interfaz gráfica de escritorio (`app_gui.py`):** Construida con **CustomTkinter**, pensada para gestionar la rutina diaria sin tener que saltar entre la app, Gmail y Google Sheets:
  - Asistente visual para configurar el perfil, ejecución en segundo plano sin congelar la ventana, logs en vivo, contador diario de consumo de IA y mensajes de error traducidos a lenguaje claro.
  - **Filtros, búsqueda y ordenamiento:** Menú desplegable por `Estado`, buscador en vivo (por puesto, empresa, fuente, email, estado o ID), ordenamiento ascendente/descendente al hacer clic en los encabezados (`ID`, `Puesto`, `Empresa`, `Score`, `Estado`) y carga de las últimas **500** ofertas.
  - **Código de colores por puntaje:** Filas tintadas sutilmente según afinidad (`80+ Alta` en verde, `60–79 Media` en azul, `menor a 60` en rojo y `sin score` en neutro) con leyenda visible.
  - **Panel lateral de postulación asistida:** Muestra metadatos del aviso, canal (`Email` o `Portal externo`), notas de evaluación/seguimiento y una **carta editable** con contador de palabras y aviso de cambios sin guardar, junto a 4 botones: **Copiar carta**, **Abrir aviso** (también disponible con doble clic en la fila), **Guardar carta** y **Marcar como Postulada** (guarda la carta actual, actualiza el estado y la fecha de hoy en Sheets y avanza a la siguiente oferta de la lista filtrada).
- **Motor dual (GUI + Terminal):** La lógica central (`main.py`) puede ejecutarse desde la interfaz gráfica, desde consola o programarse en segundo plano con *Windows Task Scheduler*, e incluye **modo simulación (`--dry-run`)**.
- **Renovación automática de sesión OAuth (`gmail_lector.py`):** Detecta tokens vencidos o revocados (`RefreshError` / `invalid_grant`) y archivos dañados, elimina automáticamente el `token_gmail.json` anterior y vuelve a abrir el navegador para re-autorizar de forma segura (con bloqueo de concurrencia mediante `threading.Lock` y solicitud `access_type="offline"` / `prompt="consent"`).
- **Pipeline completo en 4 etapas (priorizando ofertas recientes):**
  1. **Recolección (`gmail_lector.py`):** Lee alertas de empleo recientes en Gmail filtrando por etiqueta y antigüedad (`newer_than`), extrae vacantes y limpia enlaces con `BeautifulSoup`.
  2. **Persistencia y deduplicación (`hojas.py`):** Registra ofertas únicas en Google Sheets evitando duplicados por URL y gestionando estados (`Nueva` → `Evaluada` / `Descartada` → `Lista para postular` → `Postulada`). Las escrituras de cartas, estados y fechas se realizan con `valueInputOption="RAW"` para preservar saltos de línea y evitar que Sheets interprete texto como fórmulas.
  3. **Evaluación y redacción con IA (`ia.py`):** Utiliza `google-genai` (`gemini-3.5-flash-lite`) con salidas JSON estructuradas (`Pydantic`) para puntuar ofertas (0–100) según afinidad técnica y ubicación, extraer emails de contacto y redactar cartas de presentación concisas (120–180 palabras) basadas exclusivamente en hechos reales del perfil. Tanto la evaluación como la redacción procesan **primero las ofertas más nuevas** (`fecha` y fila descendentes) para priorizar la cuota diaria.
  4. **Postulación y seguimiento (`main.py`):** Procesa primero las vacantes más recientes en `Lista para postular`: crea borradores en Gmail con el CV adjunto cuando hay correo directo (respetando el tope diario) y envía un resumen consolidado para postulaciones en portales externos. Luego revisa las filas en `Postulada` **de la más antigua a la más reciente** para generar borradores/recordatorios de seguimiento tras 7 días sin respuesta.

---

## Estructura del Proyecto

```text
buscador_empleo/
├── app_gui.py             # Interfaz gráfica (filtros, colores por score y panel de postulación)
├── main.py                # Motor principal y CLI (prioriza vacantes recientes en Módulos 2–4)
├── config.py              # Constantes globales, detección de rutas (.py / .exe) y logger
├── perfil.py              # Carga, validación amigable y contador diario de uso de IA
├── gmail_lector.py        # OAuth 2.0 con auto-renovación, lectura de alertas y borradores Gmail
├── hojas.py               # CRUD, ordenamiento y escrituras RAW en Google Sheets API v4
├── ia.py                  # Evaluación estructurada y redacción con Gemini API
├── perfil_ejemplo/        # Plantilla pública de referencia para nuevos usuarios
│   ├── perfil.json
│   ├── perfil_maestro.txt
│   └── .env.example
├── perfil/                # [Ignorado por Git] Datos reales, CV, API key y token del usuario
│   ├── perfil.json
│   ├── perfil_maestro.txt
│   ├── cv.pdf
│   ├── .env
│   ├── token_gmail.json   # Token OAuth generado y renovado automáticamente
│   └── uso_ia.json
├── credentials.json       # [Ignorado por Git] Credenciales OAuth en la raíz del proyecto
├── ejecutar_buscador.bat  # Lanzador para automatización diaria en Windows
├── requirements.txt       # Dependencias del proyecto
└── .gitignore
```

---

## Instalación y Uso desde Código Fuente

1. **Clonar el repositorio y crear el entorno virtual:**
   ```powershell
   git clone [https://github.com/K4ladin/buscador-empleo-automatizado.git](https://github.com/K4ladin/buscador-empleo-automatizado.git)
   cd buscador-empleo-automatizado
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Preparar credenciales externas (costo cero):**
   - **Google Cloud Console:** Crear un proyecto, habilitar **Gmail API** y **Google Sheets API**, configurar la pantalla de consentimiento OAuth en modo *Testing* (agregando tu cuenta en *Test users / Usuarios de prueba*) y descargar el cliente OAuth de escritorio como `credentials.json` en la **raíz del proyecto** (al lado de `app_gui.py` o `BuscadorEmpleo.exe`, **no** dentro de `perfil/`).
     > *Nota:* En modo *Testing*, Google vence el token cada 7 días por seguridad. No hace falta publicar la app ni agregar una política de privacidad: cuando vence, el programa borra `token_gmail.json` y vuelve a abrir el navegador automáticamente para re-autorizar en dos clics.
   - **Google AI Studio:** Obtener una API Key gratuita de Gemini (`AIza...`) en [aistudio.google.com](https://aistudio.google.com/).
   - **Google Sheets:** Crear una planilla con una pestaña llamada **`Ofertas`** y los encabezados en la fila 1:
     `ID | Fecha | Fuente | Empresa | Puesto | Link | Descripción | Email contacto | Score | Estado | Carta | Fecha postulación | Seguimiento`
     *(Recomendación visual: fijar el alto de las filas de datos en **`30 px`** y activar **Formato → Ajuste de texto → Recortar / Clip** para que los saltos de línea de la columna `Carta` no agranden las filas).*

3. **Configurar tu perfil y ejecutar:**
   - **Opción A (Visual):** Ejecutar `python app_gui.py`, hacer clic en **Configurar mi perfil**, completar tus datos y seleccionar tu `cv.pdf` y `credentials.json`.
   - **Opción B (Manual / Terminal):** Copiar `perfil_ejemplo/` como `perfil/`, completar `perfil.json`, `perfil_maestro.txt`, `.env` y colocar `cv.pdf`, luego correr:
     ```powershell
     python main.py --dry-run   # Prueba en modo simulación sin modificar Gmail ni Sheets
     python main.py             # Ejecución real
     ```

---

## Flujo Diario de Postulación

1. **Ejecutá la búsqueda** (desde **Ejecutar búsqueda** en la GUI o de forma automática con *Task Scheduler*).
2. **Postulaciones por email directo:** Abrí **Borradores** en Gmail, revisá que el `cv.pdf` esté adjunto y enviá.
3. **Postulaciones en portales externos (sin salir de la app):** En `app_gui.py`, filtrá **Estado → `Lista para postular`**, seleccioná cada oferta, tocá **Abrir aviso** y **Copiar carta** (podés editarla antes y guardarla con **Guardar carta**), completá el formulario en el portal y apretá **Marcar como Postulada** para registrar la fecha de hoy en Google Sheets y pasar a la siguiente.

---

## Compilar Ejecutable