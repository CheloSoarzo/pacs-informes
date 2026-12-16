"""Prueba: firma del médico (imagen) en recetas, órdenes y demás documentos, en el portal y en su PDF.
Requiere el PACS en :8000 (INTEGRACION_TOKEN=token-prueba) y la agenda en :3000 con MODULO_CLINICO=1 (base nueva).
Datos ficticios."""
import base64
import io
import re
import subprocess
import tempfile
import time

import requests
from PIL import Image, ImageDraw

A, P = "http://localhost:3000", "http://localhost:8000"
fallas = 0


def chk(c, m):
    global fallas
    fallas += (not c)
    print(("OK   " if c else "FALLA ") + m)


def ses(u, c):
    s = requests.Session()
    assert s.post(A + "/api/login", json={"usuario": u, "clave": c}).ok
    return s


def png_firma():
    im = Image.new("RGBA", (300, 100), (0, 0, 0, 0))
    ImageDraw.Draw(im).line([(10, 80), (80, 20), (150, 70), (290, 15)], fill=(20, 30, 90, 255), width=5)
    b = io.BytesIO(); im.save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


adm = ses("admin", "clave-agenda-123")
adm.post(A + "/api/usuarios", json={"usuario": "dra.firma", "nombre": "Dra Firma", "clave": "clave-larga-123", "rol": "recepcion"})
adm.post(A + "/api/usuarios", json={"usuario": "meson", "nombre": "Mesón", "clave": "clave-larga-123", "rol": "recepcion"})
uid = {u["usuario"]: u["id"] for u in adm.get(A + "/api/usuarios").json()}
pid = adm.post(A + "/api/profesionales", json={"nombre": "Inés Firma", "titulo": "Dra.", "especialidad": "Medicina general",
                                               "usuario_id": uid["dra.firma"], "registro": "998877"}).json()["id"]
med, meson = ses("dra.firma", "clave-larga-123"), ses("meson", "clave-larga-123")
F = png_firma()

# Subir firma
chk(meson.put(A + f"/api/profesionales/{pid}/firma", json={"firma": F}).status_code == 403, "recepción no puede subir firmas")
chk(adm.put(A + f"/api/profesionales/{pid}/firma", json={"firma": "hola"}).status_code == 400, "un texto no es una firma: rechazado")
falso = "data:image/png;base64," + base64.b64encode(b"<script>alert(1)</script>").decode()
chk(adm.put(A + f"/api/profesionales/{pid}/firma", json={"firma": falso}).status_code == 400, "un archivo que no es imagen disfrazado de PNG: rechazado")
grande = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 72_000).decode()
chk(adm.put(A + f"/api/profesionales/{pid}/firma", json={"firma": grande}).status_code == 413, "firma de más de 70 KB: rechazada")
chk(adm.put(A + f"/api/profesionales/{pid}/firma", json={"firma": F}).ok, "el administrador sube la firma (PNG)")
lst = adm.get(A + "/api/profesionales").json()
p = next(x for x in lst if x["id"] == pid)
chk(p.get("tiene_firma") is True and "firma" not in p, "la lista de profesionales indica que tiene firma, sin cargar la imagen")
chk(adm.get(A + f"/api/profesionales/{pid}/firma").json()["firma"] == F, "la firma guardada es la misma imagen")
chk(meson.get(A + f"/api/profesionales/{pid}/firma").status_code == 403, "recepción no puede ver la imagen de la firma")

# Documento con firma
hoy = adm.get(A + "/api/citas?desde=2000-01-01&hasta=2000-01-01").ok and time.strftime("%Y-%m-%d")
RUT = "16.222.111-6"
cid = meson.post(A + "/api/citas", json={"fecha": hoy, "hora": "09:00", "equipo": f"m{pid}", "paciente": "OSCAR FIRMA FICTICIO", "rut": RUT, "sobrecupo": True})
assert cid.status_code == 201, cid.text
cid = cid.json()["id"]
at = med.post(A + "/api/clinica/atenciones", json={"rut": RUT, "cita_id": cid}).json()["id"]
rec = med.post(A + "/api/clinica/documentos", json={"tipo": "receta", "rut": RUT, "atencion_id": at, "contenido": {
    "items": [{"medicamento": "Paracetamol 500 mg comprimido", "dosis": "1 comp", "frecuencia": "cada 8 h"}]}}).json()
orden = med.post(A + "/api/clinica/documentos", json={"tipo": "orden", "rut": RUT, "atencion_id": at, "contenido": {
    "area": "imagenes", "examenes": ["Radiografía de tórax"]}}).json()
for nom, d in (("receta", rec), ("orden de exámenes", orden)):
    h = med.get(A + f"/api/clinica/documentos/{d['id']}/imprimir").text
    chk('class="fi"' in h and F[:60] in h, f"la {nom} impresa lleva la firma de la médica")
ver = requests.get(A + f"/verificar/{rec['codigo']}").text
chk(F[:60] not in ver and "Paracetamol" in ver, "la página pública de verificación muestra la receta pero no la imagen de la firma")

# Portal y PDF
clave = meson.post(A + f"/api/citas/{cid}/clave").json()["clave"]
time.sleep(4)
s = requests.Session()
csrf = re.search(r'name="csrf" value="([^"]+)"', s.get(P + "/paciente").text).group(1)
s.post(P + "/paciente", data={"csrf": csrf, "rut": RUT, "clave": clave})
t = "".join(s.get(P + "/paciente/examenes", params={"s": k}).text for k in ("recetas", "ordenes"))
ids = re.findall(r'/paciente/documento/(\d+)"', t)
chk(len(ids) == 2, "la receta y la orden están en el portal")
chk(all(F[:60] in s.get(P + f"/paciente/documento/{i}").text for i in ids), "en el portal ambos documentos se ven con la firma")
r = s.get(P + f"/paciente/documento/{ids[0]}.pdf")
with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
    f.write(r.content); f.flush()
    imgs = subprocess.run(["pdfimages", "-list", f.name], capture_output=True, text=True).stdout.strip().splitlines()[2:]
    txt = subprocess.run(["pdftotext", f.name, "-"], capture_output=True, text=True).stdout
chk(r.headers["Content-Type"] == "application/pdf" and len(imgs) >= 1 and "Inés Firma" in txt, f"el PDF del portal lleva la imagen de la firma ({len(imgs)} imagen)")

# Documentos emitidos antes de subir la firma: el portal se actualiza al subirla
adm.put(A + f"/api/profesionales/{pid}/firma", json={"firma": ""})
time.sleep(3)
chk(all(F[:60] not in s.get(P + f"/paciente/documento/{i}").text for i in ids), "al quitar la firma, el portal se actualiza sin ella")
adm.put(A + f"/api/profesionales/{pid}/firma", json={"firma": F})
time.sleep(3)
chk(all(F[:60] in s.get(P + f"/paciente/documento/{i}").text for i in ids), "al volver a subirla, los documentos ya emitidos la muestran en el portal")
# Quitar firma
chk(adm.put(A + f"/api/profesionales/{pid}/firma", json={"firma": ""}).json()["tiene_firma"] is False, "el administrador puede quitar la firma")
rec2 = med.post(A + "/api/clinica/documentos", json={"tipo": "certificado", "rut": RUT, "contenido": {"texto": "Certificado de prueba."}}).json()
chk('class="fi"' not in med.get(A + f"/api/clinica/documentos/{rec2['id']}/imprimir").text, "sin firma cargada, el documento sale con la línea para firmar a mano")
aud = adm.get(A + "/api/auditoria").json()
acc = [x.get("accion") for x in (aud if isinstance(aud, list) else aud.get("filas", []))]
chk("subir_firma" in acc and "quitar_firma" in acc, "subir y quitar la firma queda en la auditoría")
print("\nFALLAS:", fallas)
