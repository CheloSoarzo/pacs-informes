"""Prueba: el portal del paciente muestra sus horas médicas (anteriores y próximas) y sus recetas y órdenes.
Requiere el PACS en :8000 (INTEGRACION_TOKEN=token-prueba) y la agenda en :3000 con MODULO_CLINICO=1 conectada al PACS.
Datos ficticios."""
import datetime
import re
import time

import requests

A, P = "http://localhost:3000", "http://localhost:8000"
fallas = 0


def chk(c, m):
    global fallas
    fallas += (not c)
    print(("OK   " if c else "FALLA ") + m)


def dv(n):
    s, f = 0, 2
    for d in reversed(str(n)):
        s += int(d) * f
        f = 2 if f == 7 else f + 1
    r = 11 - s % 11
    return f"{n}-{'0' if r == 11 else 'K' if r == 10 else r}"


def ses(u, c):
    s = requests.Session()
    assert s.post(A + "/api/login", json={"usuario": u, "clave": c}).ok
    return s


adm = ses("admin", "clave-agenda-123")
adm.post(A + "/api/usuarios", json={"usuario": "dra.vera", "nombre": "Dra Vera", "clave": "clave-larga-123", "rol": "recepcion"})
adm.post(A + "/api/usuarios", json={"usuario": "meson", "nombre": "Mesón", "clave": "clave-larga-123", "rol": "recepcion"})
uid = {u["usuario"]: u["id"] for u in adm.get(A + "/api/usuarios").json()}
adm.post(A + "/api/profesionales", json={"nombre": "Paula Vera", "titulo": "Dra.", "especialidad": "Medicina interna", "usuario_id": uid["dra.vera"]})
m1 = "m%d" % adm.get(A + "/api/profesionales").json()[0]["id"]
med, meson = ses("dra.vera", "clave-larga-123"), ses("meson", "clave-larga-123")
from zoneinfo import ZoneInfo
hoy = datetime.datetime.now(ZoneInfo("America/Santiago")).date()
d = lambda n: (hoy + datetime.timedelta(days=n)).isoformat()
P1, P2 = dv(14555666), dv(13444555)


def cita(f, h, pac, rut, estado="agendado"):
    r = meson.post(A + "/api/citas", json={"fecha": f, "hora": h, "equipo": m1, "paciente": pac, "rut": rut, "estado": estado, "sobrecupo": True})
    assert r.status_code == 201, r.text
    return r.json()["id"]


c_pasada = cita(d(-20), "09:00", "ROSA EJEMPLO FICTICIA", P1, "atendido")
c_ausente = cita(d(-10), "10:00", "ROSA EJEMPLO FICTICIA", P1, "ausente")
c_hoy = cita(d(0), "11:00", "ROSA EJEMPLO FICTICIA", P1)
c_futura = cita(d(5), "12:00", "ROSA EJEMPLO FICTICIA", P1)
c_cancel = cita(d(6), "12:30", "ROSA EJEMPLO FICTICIA", P1, "cancelado")
c_otro = cita(d(0), "11:30", "OTRO PACIENTE PRUEBA", P2)

# la médica atiende y emite documentos
at = med.post(A + "/api/clinica/atenciones", json={"rut": P1, "cita_id": c_hoy}).json()["id"]
rec = med.post(A + "/api/clinica/documentos", json={"tipo": "receta", "rut": P1, "atencion_id": at, "contenido": {
    "items": [{"medicamento": "Losartán 50 mg comprimido", "dosis": "1 comp", "frecuencia": "cada 12 h", "duracion": "30 días"}]}}).json()
orden = med.post(A + "/api/clinica/documentos", json={"tipo": "orden", "rut": P1, "atencion_id": at, "contenido": {
    "area": "laboratorio", "examenes": ["Hemograma (0301045)", "Perfil lipídico"], "diagnostico": "Control"}}).json()
cert = med.post(A + "/api/clinica/documentos", json={"tipo": "certificado", "rut": P1, "contenido": {"texto": "Certificado de prueba."}}).json()
med.post(A + f"/api/clinica/documentos/{cert['id']}/anular", json={"motivo": "Emitido por error"})
at2 = med.post(A + "/api/clinica/atenciones", json={"rut": P2, "cita_id": c_otro}).json()["id"]
rec2 = med.post(A + "/api/clinica/documentos", json={"tipo": "receta", "rut": P2, "atencion_id": at2, "contenido": {
    "items": [{"medicamento": "Medicamento De Otro Paciente 10 mg"}]}}).json()

# recepción entrega la clave del portal
clave = meson.post(A + f"/api/citas/{c_hoy}/clave").json()["clave"]
chk(bool(clave), "recepción genera la clave del portal para una paciente que solo tiene horas médicas")
time.sleep(4)

# API sin token
chk(requests.post(P + "/api/integracion/portal", json={"registros": []}).status_code == 404, "la API del portal sin token no responde")
chk(requests.post(P + "/api/integracion/portal", json={"registros": []}, headers={"Authorization": "Bearer malo"}).status_code == 404, "con token falso tampoco")

# portal
s = requests.Session()
chk(s.get(P + "/paciente/documento/1", allow_redirects=False).status_code == 302, "documento sin ingresar: pide el ingreso")
t = s.get(P + "/paciente").text
csrf = re.search(r'name="csrf" value="([^"]+)"', t).group(1)
r = s.post(P + "/paciente", data={"csrf": csrf, "rut": P1, "clave": clave})
ini = r.text
chk("Mis accesos" in ini and "Próxima hora" in ini, "el portal abre en un inicio con la próxima hora y los accesos")
for k, et in (("examenes", "Exámenes"), ("recetas", "Recetas"), ("ordenes", "Órdenes"), ("documentos", "Certificados"), ("horas", "Mis horas")):
    chk(f"?s={k}" in ini and et in ini, f"acceso «{et}» en el inicio")
chk(re.search(r'\?s=recetas">\s*<span class="pt-badge"[^>]*>1<', ini) is not None, "«Recetas» marca 1 nueva")
chk(re.search(r'\?s=ordenes">\s*<span class="pt-badge"[^>]*>1<', ini) is not None, "«Órdenes» marca 1 nueva (la anulada no cuenta)")
chk(re.search(r'pt-prox.*?Consulta medicina interna', ini, re.S) is not None, "la próxima hora es su consulta agendada")


def todo():
    return "".join(s.get(P + "/paciente/examenes", params={"s": k}).text for k in ("examenes", "recetas", "ordenes", "documentos", "horas"))


t = todo()
chk("Mis horas" in t and "Recetas" in t, "cada sección se abre en su propia página")
ini2 = s.get(P + "/paciente/examenes").text
chk(re.search(r'\?s=recetas">\s*<span class="pt-badge"', ini2) is None, "después de abrir «Recetas», ya no marca nuevas")
chk("Dra. Paula Vera" in t and "Consulta medicina interna" in t, "cada hora muestra especialidad y profesional")
fechas = lambda n: f"{d(n)[8:10]}/{d(n)[5:7]}/{d(n)[:4]}"
chk(fechas(-20) in t and fechas(-10) in t and fechas(5) in t, "muestra horas anteriores y próximas")
chk("No asistió" in t and "Atendida" in t and "Agendada" in t, "con su estado (atendida, no asistió, agendada)")
chk(fechas(6) not in t, "las horas canceladas no aparecen")
chk("Receta médica" in t and "Orden de exámenes" in t, "lista la receta y la orden")
chk("Anulado" in t, "el certificado anulado aparece marcado como anulado")
chk("OTRO PACIENTE" not in t and "Otro Paciente" not in t, "no muestra nada de otro paciente")
ids = [int(x) for x in re.findall(r'/paciente/documento/(\d+)"', t)]
chk(len(ids) == 3, f"tres documentos con su botón Ver ({len(ids)})")
docs = {i: s.get(P + f"/paciente/documento/{i}") for i in ids}
rx = next((v for v in docs.values() if "Losartán" in v.text), None)
chk(rx is not None and rec["codigo"] in rx.text, "la receta se ve igual que la impresa, con su código de verificación")
chk(rx is not None and "Imprimir" in rx.text and "Volver" in rx.text, "tiene botones Volver e Imprimir")
csp = rx.headers.get("Content-Security-Policy", "") if rx is not None else ""
chk("default-src 'none'" in csp and "script-src 'nonce-" in csp, "la página del documento tiene una política de seguridad estricta")
chk(rx is not None and "data:" in csp and "/logos/" not in rx.text, "no depende de archivos de otro dominio")
ox = next((v for v in docs.values() if "Hemograma" in v.text), None)
chk(ox is not None and "Perfil lipídico" in ox.text, "la orden muestra los exámenes solicitados")
chk(any("DOCUMENTO ANULADO" in v.text for v in docs.values()), "el certificado anulado muestra el aviso de anulación")
# PDF descargable (funciona aunque el navegador no permita imprimir)
import subprocess, tempfile
pdfs = re.findall(r'/paciente/documento/(\d+)\.pdf', t)
chk(len(pdfs) == 2, f"la receta y la orden vigentes tienen botón «Descargar PDF» ({len(pdfs)}); el anulado no")
chk(all('Descargar PDF' in v.text for v in docs.values() if "DOCUMENTO ANULADO" not in v.text), "la página del documento también ofrece «Descargar PDF»")
def texto_pdf(i):
    r = s.get(P + f"/paciente/documento/{i}.pdf")
    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
        return r, ""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(r.content); f.flush()
        return r, subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True).stdout
textos = {i: texto_pdf(i) for i in pdfs}
rxp = next((v for v in textos.values() if "Losartán" in v[1]), None)
chk(rxp is not None and rxp[0].headers["Content-Type"] == "application/pdf" and "attachment" in rxp[0].headers.get("Content-Disposition", ""),
    "«Descargar PDF» entrega un PDF real como descarga")
chk(rxp is not None and rec["codigo"] in rxp[1] and "ROSA EJEMPLO FICTICIA" in rxp[1] and "Paula Vera" in rxp[1] and "Raxio by MSC26" in rxp[1],
    "el PDF de la receta trae paciente, médica, código de verificación y pie Raxio by MSC26")
oxp = next((v for v in textos.values() if "Hemograma" in v[1]), None)
chk(oxp is not None and "Perfil lipídico" in oxp[1], "el PDF de la orden trae los exámenes")
chk(requests.get(P + f"/paciente/documento/{pdfs[0]}.pdf", allow_redirects=False).status_code == 302, "PDF sin ingresar: pide el ingreso")
# documento de otro paciente
import sqlite3, os
dbp = os.environ.get("DB", "/tmp/run/w/app/informes.db")
otro = sqlite3.connect(dbp).execute("SELECT rowid FROM portal_clinica WHERE clave=?", (f"doc:{rec2['id']}",)).fetchone()
chk(otro is not None, "la receta del otro paciente llegó al PACS")
chk(otro is not None and s.get(P + f"/paciente/documento/{otro[0]}").status_code == 404, "pero esta paciente no puede abrirla (404)")
chk(otro is not None and s.get(P + f"/paciente/documento/{otro[0]}.pdf").status_code == 404, "ni descargar su PDF (404)")
chk(s.get(P + "/paciente/documento/999999").status_code == 404, "documento inexistente: 404")
# auditoría
aud = sqlite3.connect(dbp).execute("SELECT COUNT(*) FROM auditoria WHERE accion='portal_ver_documento'").fetchone()[0]
chk(aud >= 3, f"cada documento visto queda en la auditoría ({aud})")
# la hora cancelada después desaparece; la anulación se refleja
meson.put(A + f"/api/citas/{c_futura}", json={"fecha": d(5), "hora": "12:00", "equipo": m1, "paciente": "ROSA EJEMPLO FICTICIA", "rut": P1, "estado": "cancelado", "sobrecupo": True})
med.post(A + f"/api/clinica/documentos/{orden['id']}/anular", json={"motivo": "Cambio de exámenes"})
time.sleep(3)
t = todo()
chk(fechas(5) not in t, "al cancelar una hora, desaparece del portal")
chk(t.count("Anulado") == 2, "al anular la orden, el portal la marca anulada")
chk("Aún no hay exámenes" not in s.get(P + "/paciente/examenes").text, "el inicio no muestra «Aún no hay exámenes»")
print("\nFALLAS:", fallas)
