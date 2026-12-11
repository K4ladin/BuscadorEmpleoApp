# Buscador de Empleo Automatizado (Python + Gmail + Sheets + Gemini + CustomTkinter)

Aplicación local de escritorio y línea de comandos en Python para automatizar la recolección, evaluación semántica, redacción de cartas personalizadas y seguimiento de postulaciones laborales con **costo cero**, privacidad de datos y supervisión humana (*human-in-the-loop*).

---

## Características Principales

- **Arquitectura desacoplada del perfil (`perfil/`):** Toda la configuración personal, CV en PDF, claves de API y tokens OAuth viven aislados fuera del código fuente. Cualquier usuario puede descargar el proyecto y cargar sus datos sin tocar Python.
- **Interfaz gráfica de escritorio (`app_gui.py`):** Construida con **CustomTkinter**, incluye un asistente visual para configurar el perfil, ejecución en segundo plano sin congelar la ventana, logs en vivo, tabla interactiva de ofertas (doble clic para abrir el aviso), contador diario de consumo de IA y mensajes de error traducidos a lenguaje claro.
- **Motor dual (GUI + Terminal):** La lógica central (`main.py`) puede ejecutarse desde la interfaz gráfica, desde consola o programarse en segundo plano con *Windows Task Scheduler*, e incluye **modo simulación (`--dry-run`)**.
- **Pipeline completo en 4 etapas:**
  1. **Recolección (`gmail_lector.py`):** Lee alertas de empleo recientes en Gmail filtrando por etiqueta y antigüedad (`newer_than`), extrae vacantes y limpia enlaces con `BeautifulSoup`.
  2. **Persistencia y deduplicación (`hojas.py`):** Registra ofertas únicas en Google Sheets evitando duplicados por URL y gestionando estados (`Nueva` → `Evaluada` / `Descartada` → `Lista para postular` → `Postulada`).
  3. **Evaluación y redacción con IA (`ia.py`):** Utiliza `google-genai` (`gemini-3.5-flash-lite`) con salidas JSON estructuradas (`Pydantic`) para puntuar ofertas (0–100) según afinidad técnica y ubicación, extraer emails de contacto y redactar cartas de presentación concisas (120–180 palabras) basadas exclusivamente en hechos reales del perfil.
  4. **Postulación y seguimiento (`main.py`):** Crea borradores en Gmail con el CV adjunto cuando hay correo directo, envía un resumen consolidado para postulaciones en portales externos y genera borradores de seguimiento tras 7 días sin respuesta.

---

## Estructura del Proyecto

```text
buscador_empleo/
├── app_gui.py             # Interfaz gráfica de escritorio (CustomTkinter)
├── main.py                # Motor principal y punto de entrada por terminal (CLI)
├── config.py              # Constantes globales, detección de rutas (.py / .exe) y logger
├── perfil.py              # Carga, validación amigable y contador diario de uso de IA
├── gmail_lector.py        # Autenticación OAuth 2.0, lectura de alertas y borradores Gmail
├── hojas.py               # Operaciones CRUD y deduplicación en Google Sheets API v4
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
│   ├── token_gmail.json
│   └── uso_ia.json
├── credentials.json       # [Ignorado por Git] Credenciales OAuth de Google Cloud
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
   - **Google Cloud Console:** Crear un proyecto, habilitar **Gmail API** y **Google Sheets API**, configurar la pantalla de consentimiento OAuth (agregando tu cuenta en *Usuarios de prueba*) y descargar el cliente OAuth de escritorio como `credentials.json` en la raíz del proyecto.
   - **Google AI Studio:** Obtener una API Key gratuita de Gemini (`AIza...`) en [aistudio.google.com](https://aistudio.google.com/).
   - **Google Sheets:** Crear una planilla con una pestaña llamada **`Ofertas`** y los encabezados en la fila 1:
     `ID | Fecha | Fuente | Empresa | Puesto | Link | Descripción | Email contacto | Score | Estado | Carta | Fecha postulación | Seguimiento`

3. **Configurar tu perfil y ejecutar:**
   - **Opción A (Visual):** Ejecutar `python app_gui.py`, hacer clic en **Configurar mi perfil**, completar tus datos y seleccionar tu `cv.pdf` y `credentials.json`.
   - **Opción B (Manual / Terminal):** Copiar `perfil_ejemplo/` como `perfil/`, completar `perfil.json`, `perfil_maestro.txt`, `.env` y colocar `cv.pdf`, luego correr:
     ```powershell
     python main.py --dry-run   # Prueba en modo simulación sin modificar Gmail ni Sheets
     python main.py             # Ejecución real
     ```

---

## Compilar Ejecutable Independiente para Windows (`.exe`)

Para distribuir la aplicación a usuarios sin Python instalado, generá el paquete de escritorio con **PyInstaller** (con el entorno virtual activo):

```powershell
pyinstaller --noconfirm --onedir --windowed --name "BuscadorEmpleo" --collect-all customtkinter --collect-data googleapiclient --collect-data certifi app_gui.py
```

- El ejecutable quedará en `dist\BuscadorEmpleo\BuscadorEmpleo.exe`.
- Al abrirlo por primera vez en otra PC, el botón **Configurar mi perfil** creará automáticamente la carpeta `perfil/` junto al `.exe`.