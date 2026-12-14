"""Prueba: módulos nuevos de la agenda — tótem, llamado (pantalla y box), médicos con ficha clínica e historial.
Requiere la agenda en localhost:3000 con MODULO_CLINICO=1 MODULO_TURNOS=1, ADMIN_CLAVE=clave-agenda-123 y base nueva.
Todos los datos son ficticios."""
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
    r = s.post(A + "/api/login", json={"usuario": u, "clave": c})
    assert r.ok, (u, r.text)
    return s


adm = ses("admin", "clave-agenda-123")
for u, rol in [("dra.rojas", "recepcion"), ("dr.soto", "recepcion"), ("meson", "recepcion"), ("visor", "lectura")]:
    adm.post(A + "/api/usuarios", json={"usuario": u, "nombre": u, "clave": "clave-larga-123", "rol": rol})
uid = {u["usuario"]: u["id"] for u in adm.get(A + "/api/usuarios").json()}

# ---------- profesionales ----------
r = adm.post(A + "/api/profesionales", json={"nombre": "Ana Rojas", "especialidad": "Medicina interna", "usuario_id": uid["dra.rojas"],
                                             "fonasa_nivel": 1, "fonasa_total": 20000, "fonasa_bonif": 12000, "particular": 30000})
chk(r.status_code in (200, 201), "admin crea profesional 1 vinculado a un usuario")
adm.post(A + "/api/profesionales", json={"nombre": "Pedro Soto", "especialidad": "Traumatología", "usuario_id": uid["dr.soto"]})
profs = {p["nombre"]: p["id"] for p in adm.get(A + "/api/profesionales").json()}
m1, m2 = "m%d" % profs["Ana Rojas"], "m%d" % profs["Pedro Soto"]
chk(adm.post(A + "/api/profesionales", json={"nombre": "X", "usuario_id": uid["dra.rojas"]}).status_code == 409, "un usuario no puede vincularse a dos médicos")
chk(adm.post(A + "/api/profesionales", json={"nombre": "Y", "usuario_id": uid["admin"]}).status_code == 400, "no se puede vincular un usuario administrador")
chk(adm.post(A + "/api/profesionales", json={"nombre": "Z", "fonasa_nivel": 1, "fonasa_total": 1000, "fonasa_bonif": 5000}).status_code == 400,
    "bonificación mayor que el total: rechazada")
rojas, soto, meson, visor = ses("dra.rojas", "clave-larga-123"), ses("dr.soto", "clave-larga-123"), ses("meson", "clave-larga-123"), ses("visor", "clave-larga-123")

# ---------- citas de hoy ----------
cfg_t = adm.get(A + "/api/turnos").json()
hoy = cfg_t["hoy"]
P1, P2, P3 = dv(15111222), dv(16222333), dv(17333444)


def cita(eq, hora, pac, rut):
    r = meson.post(A + "/api/citas", json={"fecha": hoy, "hora": hora, "equipo": eq, "paciente": pac, "rut": rut,
                                           "fecha_nac": "1980-05-10", "sobrecupo": True})
    assert r.status_code == 201, r.text
    return r.json()["id"]


c1 = cita(m1, "10:00", "CAMILA PRUEBA FICTICIA", P1)
c2 = cita(m2, "10:20", "JORGE EJEMPLO DEMO", P2)
c3 = cita(m1, "11:00", "LUISA TEST APELLIDO", P3)
chk(True, "recepción agenda 3 citas de hoy en las agendas de los médicos")

# ---------- tótem ----------
chk(requests.get(A + "/api/turnos/publico").status_code == 403, "tótem sin clave de dispositivo: rechazado")
chk(requests.post(A + "/api/turnos/totem", json={"k": "inventada", "tipo": "general"}).status_code == 403, "tótem con clave falsa: rechazado")
chk(meson.put(A + "/api/turnos/config", json={"nueva_clave": True}).status_code == 403, "recepción no puede cambiar la clave del tótem")
k = adm.put(A + "/api/turnos/config", json={"nueva_clave": True, "mostrar_nombre": True}).json()["clave"]
chk(len(k) >= 16, "admin genera clave de dispositivo")
chk(requests.get(A + "/api/turnos/publico", params={"k": k}).ok, "tótem con clave válida: entra")
chk(requests.get(A + "/totem").ok and requests.get(A + "/pantalla").ok, "páginas /totem y /pantalla disponibles")
chk(requests.get(A + "/turnos", allow_redirects=False).status_code == 302, "panel /turnos sin sesión: pide ingresar")

t = requests.post(A + "/api/turnos/totem", json={"k": k, "rut": P1}).json()
chk(t.get("codigo") == "C-001" and t.get("nombre") == "CAMILA", f"tótem con RUT con hora: número C-001 y saludo ({t.get('codigo')})")
chk("JORGE" not in t.get("mensaje", "") and "FICTICIA" not in str(t), "el tótem no muestra el apellido completo")
est = {c["id"]: c["estado"] for c in meson.get(A + f"/api/citas?desde={hoy}&hasta={hoy}").json()}
chk(est.get(c1) == "llego", "la cita queda «llegó» al sacar número")
t2 = requests.post(A + "/api/turnos/totem", json={"k": k, "rut": P1}).json()
chk(t2.get("repetido") and t2.get("codigo") == "C-001", "sacar número dos veces devuelve el mismo")
chk(requests.post(A + "/api/turnos/totem", json={"k": k, "rut": "12345678-9"}).status_code == 400, "RUT inválido en el tótem: rechazado")
t3 = requests.post(A + "/api/turnos/totem", json={"k": k, "rut": dv(9876543)}).json()
chk(t3.get("sin_cita") and t3["codigo"].startswith("A-"), "RUT sin hora: número de fila general y aviso a recepción")
t4 = requests.post(A + "/api/turnos/totem", json={"k": k, "tipo": "general"}).json()
chk(t4["codigo"] == "A-002", "botón general entrega A-002")
requests.post(A + "/api/turnos/totem", json={"k": k, "rut": P2})
requests.post(A + "/api/turnos/totem", json={"k": k, "rut": P3})

# ---------- llamado ----------
chk(visor.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1"}).status_code == 403, "usuario de solo lectura no puede llamar")
chk(meson.post(A + "/api/turnos/llamar", json={}).status_code == 400, "llamar sin mesón: pide el mesón")
ll = meson.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1"}).json()
chk(ll.get("codigo") == "C-001", f"recepción llama al más antiguo de la fila ({ll.get('codigo')})")
pan = requests.get(A + "/api/turnos/pantalla", params={"k": k}).json()
chk(pan["actual"] and pan["actual"]["codigo"] == "C-001" and pan["actual"]["puesto"] == "Mesón 1", "la pantalla muestra C-001 → Mesón 1")
chk(pan["actual"]["nombre"] in ("CAMILA P.", "Camila P."), f"con «mostrar nombre» la pantalla muestra nombre corto ({pan['actual']['nombre']})")
chk(requests.get(A + "/api/turnos/pantalla").status_code == 403, "pantalla sin clave: rechazada")
adm.put(A + "/api/turnos/config", json={"mostrar_nombre": False})
chk(requests.get(A + "/api/turnos/pantalla", params={"k": k}).json()["actual"]["nombre"] == "", "sin «mostrar nombre» la pantalla no muestra el nombre")
ll2 = meson.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 1", "id": ll["id"]}).json()
chk(ll2["llamadas"] == 2, "volver a llamar suma la llamada (para repetir la voz)")
r = meson.post(A + f"/api/turnos/{ll['id']}/atendido").json()
chk(r.get("a_sala") and r["etapa"] == "box", "recepción termina: el paciente con médico pasa a la sala de espera del box")

# médico llama a su paciente
chk(soto.post(A + "/api/turnos/llamar", json={"puesto": "Box 2", "id": ll["id"]}).status_code == 403, "un médico no puede llamar a un paciente de otro")
lista_soto = soto.get(A + "/api/turnos").json()["turnos"]
chk(all(x["agenda"] == m2 for x in lista_soto), "el médico ve en su panel solo turnos de su agenda")
lm = rojas.post(A + "/api/turnos/llamar", json={"puesto": "Box 3"}).json()
chk(lm.get("codigo") == "C-001", f"la médica llama a su siguiente paciente que ya pasó por recepción ({lm.get('codigo')})")
pan = requests.get(A + "/api/turnos/pantalla", params={"k": k}).json()
chk(pan["actual"]["puesto"] == "Box 3" and "Rojas" not in str(pan["actual"]), "la pantalla muestra solo el box, sin el nombre del médico")
aus = meson.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 2", "solo": "A"}).json()
chk(aus["codigo"].startswith("A-"), "«solo A» llama a la fila general")
chk(meson.post(A + f"/api/turnos/{aus['id']}/ausente").json()["estado"] == "ausente", "marcar ausente")
chk(meson.post(A + "/api/turnos/llamar", json={"puesto": "Mesón 2", "id": aus["id"]}).status_code == 409, "un turno cerrado no se puede volver a llamar")
man = meson.post(A + "/api/turnos/manual", json={"nombre": "Paciente Sin Tótem"})
chk(man.status_code == 201 and man.json()["codigo"].startswith("A-"), "recepción entrega número a mano")
chk(visor.post(A + "/api/turnos/manual", json={}).status_code == 403, "solo lectura no entrega números")
est_t = adm.get(A + f"/api/turnos/estadisticas?desde={hoy}&hasta={hoy}").json()
chk(est_t["total"] >= 6 and est_t["ausentes"] >= 1, f"estadísticas del día ({est_t['total']} turnos, {est_t['ausentes']} ausentes)")
chk(meson.get(A + "/api/turnos/estadisticas").status_code == 403, "estadísticas solo para administrador")
vv = adm.post(A + "/api/turnos/videos?nombre=../../x.mp4", data=b"x")
chk(vv.status_code == 201 and [v["nombre"] for v in vv.json()["videos"]] == ["x.mp4"], "nombre de video con «../» queda solo como x.mp4 dentro de la carpeta de videos")
chk(adm.post(A + "/api/turnos/videos?nombre=malo.exe", data=b"x").status_code == 400, "subir video que no es .mp4/.webm: rechazado")
chk(requests.get(A + "/videos/..%2f..%2fagenda.db").status_code in (403, 404), "no se pueden leer archivos fuera de videos")

# ---------- ficha clínica ----------
chk(adm.get(A + "/api/clinica/yo").status_code == 403, "el administrador no ve la ficha clínica")
chk(meson.get(A + f"/api/clinica/paciente?rut={P1}").status_code == 403, "recepción no ve la ficha clínica")
chk(requests.get(A + f"/api/clinica/paciente?rut={P1}").status_code == 401, "sin sesión: 401")
dia = rojas.get(A + "/api/clinica/dia").json()
chk({c["id"] for c in dia["citas"]} == {c1, c3}, "la médica ve solo sus pacientes del día")
chk(rojas.get(A + f"/api/clinica/paciente?rut={P2}").status_code == 403, "la médica NO puede abrir la ficha de un paciente de otro médico")
chk(rojas.get(A + f"/api/clinica/cita/{c2}").status_code == 404, "ni la cita de otro médico")
f = rojas.get(A + f"/api/clinica/paciente?rut={P1}").json()
chk(f["paciente"]["paciente"].startswith("CAMILA") and int(str(f["paciente"]["edad"]).split()[0]) >= 40, "ficha con datos y edad del paciente")
r = rojas.put(A + "/api/clinica/antecedentes", json={"rut": P1, "alergias": "PENICILINA (dato ficticio)", "morbidos": "HTA"})
chk(r.ok and "PENICILINA" in r.json().get("alergias", ""), "guarda antecedentes y alergias")
rojas.put(A + "/api/clinica/antecedentes", json={"rut": P1, "alergias": "PENICILINA (dato ficticio)", "morbidos": "HTA, DM2"})
a = rojas.post(A + "/api/clinica/atenciones", json={"rut": P1, "cita_id": c1})
chk(a.status_code == 201, "abre atención (borrador) desde la cita")
aid = a.json()["id"]
chk(rojas.post(A + "/api/clinica/atenciones", json={"rut": P1, "cita_id": c1}).json()["id"] == aid, "abrir de nuevo devuelve el mismo borrador")
chk(rojas.post(A + "/api/clinica/atenciones", json={"rut": P1, "cita_id": c2}).status_code in (400, 403), "no se puede usar la cita de otro paciente")
est = {c["id"]: c["estado"] for c in meson.get(A + f"/api/citas?desde={hoy}&hasta={hoy}").json()}
chk(est.get(c1) == "atendido", "la cita pasa a «atendido» al abrir la atención")
chk(rojas.post(A + f"/api/clinica/atenciones/{aid}/firmar").status_code == 400, "no se firma una atención vacía")
xss = "<img src=x onerror=alert(1)>"
r = rojas.put(A + f"/api/clinica/atenciones/{aid}", json={"motivo": "Control " + xss, "anamnesis": "Refiere cefalea.", "plan": "Exámenes",
                                                          "signos": {"pa": "130/80", "fc": "72"}, "diagnosticos": [{"codigo": "i10", "nombre": "Hipertensión esencial"}]})
chk(r.ok and r.json()["diagnosticos"][0]["codigo"] == "I10", "guarda motivo, signos y diagnóstico CIE-10 (en mayúsculas)")
chk(soto.put(A + f"/api/clinica/atenciones/{aid}", json={"motivo": "x"}).status_code == 403, "otro médico no puede escribir la atención")
chk(soto.post(A + f"/api/clinica/atenciones/{aid}/firmar").status_code == 403, "otro médico no puede firmarla")
rec = rojas.post(A + "/api/clinica/documentos", json={"tipo": "receta", "rut": P1, "atencion_id": aid,
                                                       "contenido": {"items": [{"medicamento": "Paracetamol 500 mg comprimido", "dosis": "1 comp", "frecuencia": "cada 8 h"}]}})
chk(rec.status_code == 201 and rec.json().get("codigo"), "emite receta con código de verificación")
did, cod = rec.json()["id"], rec.json()["codigo"]
chk(rojas.post(A + "/api/clinica/documentos", json={"tipo": "receta", "rut": P1, "contenido": {"items": []}}).status_code == 400, "receta sin medicamentos: rechazada")
chk(rojas.post(A + "/api/clinica/documentos", json={"tipo": "virus", "rut": P1, "contenido": {}}).status_code == 400, "tipo de documento inventado: rechazado")
o = rojas.post(A + "/api/clinica/documentos", json={"tipo": "orden", "rut": P1, "atencion_id": aid,
                                                     "contenido": {"area": "imagenes", "examenes": ["Tomografía computarizada de cráneo encefálica (0403001)"], "diagnostico": "Cefalea"}})
chk(o.status_code == 201, f"emite orden de exámenes ({o.status_code} {o.text[:80] if not o.ok else ''})")
o2 = rojas.post(A + "/api/clinica/documentos", json={"tipo": "orden", "rut": P1, "atencion_id": aid,
                                                      "contenido": {"area": "imagenes", "examenes": [{"codigo": "0401070", "nombre": "Radiografía de tórax"}]}})
chk(o2.ok and o2.json()["contenido"]["examenes"] == ["Radiografía de tórax (0401070)"], "orden con examen como objeto se guarda legible (no «[object Object]»)")
chk(rojas.delete(A + f"/api/clinica/atenciones/{aid}").status_code == 409, "no se descarta un borrador que ya tiene documentos")
imp = rojas.get(A + f"/api/clinica/documentos/{did}/imprimir")
chk(imp.ok and "Paracetamol" in imp.text and cod in imp.text, "imprime la receta con el código")
chk("Raxio by MSC26" in imp.text, "pie del documento impreso con «© 2026 Raxio by MSC26»")
oi = rojas.get(A + f"/api/clinica/documentos/{o.json()['id']}/imprimir").text
chk("cráneo encefálica" in oi and "[object" not in oi, "la orden impresa muestra el examen con su código")
chk(soto.get(A + f"/api/clinica/documentos/{did}/imprimir").status_code == 403, "otro médico sin relación con el paciente no imprime su receta")
ver = requests.get(A + f"/verificar/{cod}")
chk(ver.ok and "Paracetamol" in ver.text and cod in ver.text, "verificación pública (farmacia) muestra la receta emitida con su código")
chk(len(cod) >= 11, "el código de verificación no es adivinable (10 caracteres)")
chk("no" in requests.get(A + "/verificar/CODIGO-FALSO").text.lower(), "código falso: no verificado")
f = rojas.post(A + f"/api/clinica/atenciones/{aid}/firmar")
chk(f.ok and f.json()["firmada"], "firma la atención")
chk(rojas.put(A + f"/api/clinica/atenciones/{aid}", json={"motivo": "cambio"}).status_code == 409, "atención firmada ya no se edita")
ad = rojas.post(A + f"/api/clinica/atenciones/{aid}/adenda", json={"texto": "Adenda: se agrega control en 1 mes."})
chk(ad.status_code == 201 and len(ad.json().get("adendas", [])) == 1, "agrega adenda a la atención firmada")
an = rojas.post(A + f"/api/clinica/documentos/{did}/anular", json={"motivo": "Error de dosis"})
chk(an.ok and an.json()["anulado"], "anula la receta con motivo")
chk("anulad" in requests.get(A + f"/verificar/{cod}").text.lower(), "la verificación pública muestra la receta anulada")

# ---------- historial entre médicos ----------
# Paciente P1 consulta también con el Dr. Soto (otro día): el Dr. Soto ve el historial firmado de la Dra. Rojas
manana = requests.get(A + "/api/turnos/publico", params={"k": k}) and None
c4 = meson.post(A + "/api/citas", json={"fecha": hoy, "hora": "12:00", "equipo": m2, "paciente": "CAMILA PRUEBA FICTICIA", "rut": P1, "sobrecupo": True}).json()["id"]
fs = soto.get(A + f"/api/clinica/paciente?rut={P1}").json()
chk(any(x["id"] == aid for x in fs["atenciones"]), "historial: otro médico tratante ve la atención firmada anterior")
chk("PENICILINA" in (fs["antecedentes"].get("alergias") or ""), "historial: ve alergias registradas por otro médico")
chk(len(fs["consultas"]) >= 2, "historial: lista de consultas del paciente con todos los médicos")
b2 = soto.post(A + "/api/clinica/atenciones", json={"rut": P1, "cita_id": c4}).json()
fr = rojas.get(A + f"/api/clinica/paciente?rut={P1}").json()
chk(all(x["id"] != b2["id"] for x in fr["atenciones"]), "los borradores sin firmar solo los ve su autor")
chk(soto.delete(A + f"/api/clinica/atenciones/{b2['id']}").ok, "descarta un borrador propio sin documentos")
est = {c["id"]: c["estado"] for c in meson.get(A + f"/api/citas?desde={hoy}&hasta={hoy}").json()}
chk(est.get(c4) == "llego", f"al descartar el borrador la cita vuelve a «llegó» ({est.get(c4)})")
chk(est.get(c1) == "atendido", "la cita con atención firmada sigue «atendido»")
# auditoría de accesos a la ficha
aud = adm.get(A + f"/api/auditoria?rut={P1}").json()
acc = {x["accion"] for x in aud}
chk({"ver_ficha", "firmar_atencion", "emitir_receta", "anular_documento", "adenda"} <= acc, f"auditoría registra accesos y acciones sobre la ficha ({len(aud)})")
chk(meson.get(A + f"/api/auditoria?rut={P1}").status_code == 403, "recepción no ve la auditoría clínica")

# ---------- medicamentos habituales ----------
mm = rojas.post(A + "/api/clinica/medicamentos", json={"medicamento": "Losartán 50 mg comprimido", "dosis": "1 comp", "frecuencia": "cada 12 h"})
chk(mm.status_code == 201, "médico agrega medicamento habitual")
chk(rojas.post(A + "/api/clinica/medicamentos", json={"medicamento": "losartán 50 mg comprimido"}).status_code == 409, "duplicado: rechazado")
chk(meson.post(A + "/api/clinica/medicamentos", json={"medicamento": "X"}).status_code == 403, "recepción no edita medicamentos")
sg = rojas.get(A + "/api/clinica/sugerencias?tipo=medicamento&q=losar").json()
chk(any("Losart" in str(x) for x in (sg if isinstance(sg, list) else sg.get("sugerencias", sg))), "sugerencias de medicamentos incluye el habitual")
for q in ["tac craneo", "tac cerebro", "tc de cerebro", "rx torax", "eco abdominal", "glicemia", "hemograma"]:
    chk(len(rojas.get(A + "/api/clinica/sugerencias", params={"tipo": "examen", "q": q}).json()) > 0, f"sugerencia de examen Fonasa para «{q}»")
liq = adm.get(A + f"/api/profesionales/liquidacion?desde={hoy}&hasta={hoy}")
chk(liq.ok, "liquidación por médico responde")
print("\nFALLAS:", fallas)
