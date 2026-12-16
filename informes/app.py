"""App de informes radiológicos sobre Orthanc.

Flujo: el equipo envía el estudio al PACS → aparece en la lista → se asigna a un radiólogo →
el radiólogo dicta (audio) o escribe → la transcripcionista transcribe y envía a validación →
el radiólogo valida y firma → PDF, link, correo y registro de la entrega al paciente.

Módulos:
  core.py           configuración, sesión, utilidades
  servicios.py      validar, enviar correo, registrar entregas, asignar
  rutas_trabajo.py  login, lista de trabajo, acciones masivas, filtros, exportar, cola de dictados, estadísticas
  rutas_estudio.py  pantalla del estudio, informe, dictados, notas, entregas
  rutas_publico.py  links y página del paciente, PDF, imágenes
  rutas_pacs.py     control de acceso al visor/PACS, dictado con Whisper
  rutas_admin.py    usuarios, perfiles, plantillas, frases, ajustes, auditoría
  rutas_equipos.py  equipos autorizados a enviar por internet (lista blanca DICOM)
  transcripcion_auto.py  cola de transcripción automática de dictados (Whisper)
  pwa.py            portal del paciente como app instalable (manifest y service worker)
  biometria.py      portal del paciente: entrar con huella o cara (WebAuthn, solo llaves públicas)
"""
import os

from core import app  # noqa: F401  (gunicorn usa app:app)
import rutas_trabajo  # noqa: F401,E402
import rutas_estudio  # noqa: F401,E402
import rutas_publico  # noqa: F401,E402
import rutas_pacs  # noqa: F401,E402
import rutas_admin  # noqa: F401,E402
import rutas_equipos  # noqa: F401,E402
import integracion  # noqa: F401,E402  (agenda: órdenes, worklist y portal del paciente)
import cd_paciente  # noqa: F401,E402  (CD/DVD del paciente con visor)
import medicos_solicitantes  # noqa: F401,E402  (acceso de médicos solicitantes a sus exámenes)
import clinica_entrada  # noqa: F401,E402  (médicos de atención: entran desde la ficha clínica de la agenda)
import horos  # noqa: F401,E402  (nodos DICOM y «Abrir en Horos / OsiriX»)
import pwa  # noqa: F401,E402  (portal del paciente instalable como app)
import biometria  # noqa: F401,E402  (portal del paciente: entrar con huella o cara)
import transcripcion_auto  # noqa: E402  (borrador automático de los dictados con Whisper)

transcripcion_auto.iniciar()  # retoma los dictados que quedaron por transcribir

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=os.environ.get("DEBUG") == "1")
