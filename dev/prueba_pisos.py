"""Prueba: turnos con pisos (un tótem, recepción y médicos en dos pisos; la pantalla muestra y anuncia el piso).
Requiere la agenda en :3000 con MODULO_CLINICO=1 MODULO_TURNOS=1 y base nueva. Datos ficticios."""
import requests

A = "http://localhost:3000"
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
for u in ("meson1", "meson2", "dr.piso"):
    adm.post(A + "/api/usuarios", json={"usuario": u, "nombre": u, "clave": "clave-larga-123", "rol": "recepcion"})
uid = {u["usuario"]: u["id"] for u in adm.get(A + "/api/usuarios").json()}
adm.post(A + "/api/profesionales", json={"nombre": "Marta Piso", "titulo": "Dra.", "especialidad": "Medicina general", "usuario_id": uid["dr.piso"]})
m1 = "m%d" % adm.get(A + "/api/profesionales").json()[0]["id"]
r1, r2, med = ses("meson1", "clave-larga-123"), ses("meson2", "clave-larga-123"), ses("dr.piso", "clave-larga-123")
k = adm.put(A + "/api/turnos/config", json={"nueva_clave": True, "mostrar_nombre": False}).json()["clave"]

# 1. Sin pisos: funciona como siempre
cfg = adm.get(A + "/api/turnos").json()
chk(cfg["pisos"] == [], "sin configurar, el centro no tiene pisos")
requests.post(A + "/api/turnos/totem", json={"k": k, "tipo": "general"})
l0 = r1.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1"})
chk(l0.ok and l0.json()["piso"] == "" and l0.json()["donde"] == "Mesón 1", "sin pisos el llamado no pide piso (igual que antes)")
r1.post(A + f"/api/turnos/{l0.json()['id']}/atendido")

# 2. Configurar pisos (solo administrador)
chk(r1.put(A + "/api/turnos/config", json={"pisos": "Piso 1, Piso 2"}).status_code == 403, "recepción no puede configurar los pisos")
c = adm.put(A + "/api/turnos/config", json={"pisos": " Piso 1 ;piso 1, Piso   2 ,, "}).json()
chk(c["pisos"] == ["Piso 1", "Piso 2"], f"admin guarda los pisos (limpia repetidos y espacios): {c['pisos']}")
chk(r1.get(A + "/api/turnos").json()["pisos"] == ["Piso 1", "Piso 2"], "recepción recibe la lista de pisos")
chk(med.get(A + "/api/turnos").json()["pisos"] == ["Piso 1", "Piso 2"], "el médico también")

# 3. Un solo tótem, fila común: recepcionistas de ambos pisos llaman al siguiente
hoy = adm.get(A + "/api/turnos").json()["hoy"]
P = dv(15444333)
cid = r1.post(A + "/api/citas", json={"fecha": hoy, "hora": "10:00", "equipo": m1, "paciente": "LUIS PISO FICTICIO", "rut": P, "sobrecupo": True}).json()["id"]
tC = requests.post(A + "/api/turnos/totem", json={"k": k, "rut": P}).json()
tA = requests.post(A + "/api/turnos/totem", json={"k": k, "tipo": "general"}).json()
chk(tC["codigo"].startswith("C-") and tA["codigo"].startswith("A-"), "el único tótem entrega los números de todos")
chk(r2.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1"}).status_code == 400, "con pisos, llamar sin piso pide elegirlo")
chk(r2.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1", "piso": "Piso 9"}).status_code == 400, "un piso que no existe: rechazado")
a = r2.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1", "piso": "piso 2"}).json()
chk(a["piso"] == "Piso 2" and a["donde"] == "Mesón 1 · Piso 2", f"recepcionista del 2.º piso llama: {a['codigo']} → {a['donde']}")
b = r1.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1", "piso": "Piso 1"}).json()
chk(b["donde"] == "Mesón 1 · Piso 1" and b["id"] != a["id"], f"recepcionista del 1.er piso llama al siguiente: {b['codigo']} → {b['donde']}")
# 4. Pantalla (las dos TV muestran lo mismo y suenan con cada llamado)
pan = requests.get(A + "/api/turnos/pantalla", params={"k": k}).json()
chk(pan["actual"]["piso"] == "Piso 1" and pan["actual"]["donde"] == "Mesón 1 · Piso 1", "la pantalla muestra el último llamado con su piso")
chk(any(x["donde"] == "Mesón 1 · Piso 2" for x in pan["anteriores"]), "y en «anteriores» el llamado del otro piso")
# 5. El médico llama desde su box en el piso que elige
turno_c = a if a["codigo"].startswith("C-") else b
quien = r2 if turno_c is a else r1
x = quien.post(A + f"/api/turnos/{turno_c['id']}/atendido").json()
chk(x.get("a_sala"), "recepción termina: el paciente pasa a la sala del médico")
chk(med.post(A + "/api/turnos/llamar", json={"id": turno_c["id"], "puesto": "Box 4"}).status_code == 400, "el médico también debe elegir piso")
import time
time.sleep(1.2)
m = med.post(A + "/api/turnos/llamar", json={"id": turno_c["id"], "puesto": "Box 4", "piso": "Piso 2"}).json()
chk(m["donde"] == "Box 4 · Piso 2", "el médico llama: Box 4 · Piso 2")
pan = requests.get(A + "/api/turnos/pantalla", params={"k": k}).json()
chk(pan["actual"]["donde"] == "Box 4 · Piso 2" and "Piso" not in (pan["actual"]["nombre"] or "") and "Marta" not in str(pan["actual"]),
    "la pantalla muestra el box y el piso, sin el nombre del médico")
m2 = med.post(A + "/api/turnos/llamar", json={"id": turno_c["id"], "puesto": "Box 7", "piso": "Piso 1"}).json()
chk(m2["donde"] == "Box 7 · Piso 1" and m2["llamadas"] == m["llamadas"] + 1, "otro día u otro box: el médico cambia de piso al volver a llamar")
# 6. Estadísticas por puesto con piso
st = adm.get(A + f"/api/turnos/estadisticas?desde={hoy}&hasta={hoy}").json()
chk("Mesón 1 · Piso 1" in st["por_puesto"] and "Box 7 · Piso 1" in st["por_puesto"] and "Mesón 1" in st["por_puesto"], f"estadísticas por mesón y piso: {st['por_puesto']}")
# 7. Quitar los pisos vuelve al modo normal
chk(adm.put(A + "/api/turnos/config", json={"pisos": ""}).json()["pisos"] == [], "al borrar los pisos el centro vuelve a funcionar sin piso")
requests.post(A + "/api/turnos/totem", json={"k": k, "tipo": "general"})
chk(r1.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1"}).ok, "y se llama sin piso")
print("\nFALLAS:", fallas)
