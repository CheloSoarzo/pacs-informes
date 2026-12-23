"""v1.2.3: unir a mano un estudio con una cita anterior del mismo RUT (el paciente vino otro día).
Usa mock_orthanc + app en :8000 con base vacía (ADMIN_PASSWORD=clave-prueba-123 INTEGRACION_TOKEN=token-prueba)."""
import re
import sys
from datetime import date, timedelta

import requests

P = "http://localhost:8000"
TOK = {"Authorization": "Bearer token-prueba"}
ESTUDIO, RUT = "est-ct", "12.345.678-5"      # estudio de hoy en el PACS simulado
fallas = 0


def chk(c, m):
    global fallas
    fallas += (not c)
    print(("OK   " if c else "FALLA ") + m)


def orden(n, dias, rut=RUT, estado="agendado", equipo="tc", nombre="Paciente Prueba"):
    f = (date.today() - timedelta(days=dias)).isoformat()
    requests.post(P + "/api/integracion/ordenes", headers=TOK, json={"ordenes": [{
        "accesion": f"F{n}", "cita_id": n, "fecha": f, "hora": "10:00", "equipo": equipo, "paciente": nombre, "rut": rut,
        "examen": f"EXAMEN {n}", "examenes": [{"codigo": "", "nombre": f"EXAMEN {n}"}], "estado": estado,
        "pagado": True}]}).raise_for_status()
    return f


s = requests.Session()
s.post(P + "/login", data={"usuario": "admin", "clave": "clave-prueba-123"})
f17 = orden(1, 17)
orden(2, 17, estado="cancelado")
orden(3, 17, rut="11.111.111-1")
orden(4, 61)
orden(5, -10)


def estados():
    return {e["accesion"]: e["estado"] for e in requests.get(P + "/api/integracion/estados", headers=TOK).json()["estados"]}


chk("F1" not in estados(), "no se une sola con la cita de otra fecha")
t = s.get(P + "/estudio/" + ESTUDIO).text
op = {v: a for v, a in re.findall(r'name="accesion" value="(\w+)" required ?(\w*)', t)}
chk("F1" in op, "ofrece la cita de 17 días antes, mismo RUT")
chk(op.get("F1") == "", "no viene marcada")
chk(not {"F2", "F3", "F4", "F5"} & set(op), f"no ofrece cancelada, otro RUT, más de 60 días ni futura lejana ({sorted(op)})")
chk("/".join(reversed(f17.split("-"))) in t and "La cita es de otro día" in t, "fecha dd/mm/aaaa y aviso")
if "--ver" in sys.argv:
    open("/home/claude/prev/antes.html", "w").write(t)
cs = re.search(r'name="csrf" value="([^"]+)"', t).group(1)
s.post(P + f"/estudio/{ESTUDIO}/orden", data={"csrf": cs, "accesion": "F1"})
chk(estados().get("F1") == "imagenes", "la agenda recibe «con imágenes» para esa cita")
t = s.get(P + "/estudio/" + ESTUDIO).text
chk("Orden de agenda · F1" in t, "el estudio muestra su cita")
s.post(P + f"/estudio/{ESTUDIO}/orden", data={"csrf": cs, "accion": "quitar"})
chk(estados().get("F1") == "sin_imagenes", "se puede separar y no vuelve a unirse sola")
# cita del mismo día: sigue uniéndose sola
orden(6, 0)
chk(estados().get("F6") == "imagenes", "la cita del mismo día se une sola, como siempre")
print("FALLAS:", fallas)
sys.exit(bool(fallas))
