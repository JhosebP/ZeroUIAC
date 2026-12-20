# RC-001 · Avisos de terceros para evaluación controlada

Consulte licenses/Python.txt y los textos incluidos en licenses por distribución. ENTORNO.txt reproduce declaraciones de metadatos del entorno de compilación, incluidas herramientas y dependencias que pueden no formar parte del ejecutable. Las declaraciones no sustituyen los textos originales ni acreditan autorización global.

- Python incluye los términos PSF. PyInstaller declara GPL con excepción para ejecutables. Revisar por separado sus hooks.
- FastAPI y SoundDevice declaran MIT. Uvicorn, Starlette y PyAutoGUI declaran BSD. Certifi declara MPL 2.0 y aporta el fichero público de autoridades de confianza. NumPy incluye avisos BSD y de bibliotecas vinculadas.
- MediaPipe y el paquete OpenCV contrib declaran Apache 2.0. Revisar las condiciones específicas de modelos y DLL, en particular FFmpeg y el binario adicional de OpenCV.
- Vosk API publica Apache 2.0 en https://github.com/alphacep/vosk-api . El modelo local conserva el README de AC Technologies LLC en _internal/resources/models/vosk-es. El catálogo https://alphacephei.com/vosk/models identifica vosk-model-small-es-0.42 bajo Apache 2.0. Coinciden las métricas del README, pero falta verificar procedencia y versión exacta del recurso local. Véase también el texto Apache en licenses/mediapipe.
- El frontend conserva _internal/frontend/zeroui-dashboard/www/3rdpartylicenses.txt. Tcl/Tk, fuentes y otros recursos mantienen avisos disponibles en _internal.
- Queda pendiente verificar obligaciones de MouseInfo (GPLv3+ según metadatos), PyGetWindow, flatbuffers, sentencepiece, tqdm, PortAudio/ASIO, Tcl/Tk, OpenSSL, runtimes Microsoft, modelos y componentes nativos. Confirmar qué componentes están incorporados y completar textos, atribuciones y obligaciones de código fuente aplicables antes de cualquier entrega externa.

No publicar ni redistribuir esta candidata.
